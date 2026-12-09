"""Gravacao do coletor no PostgreSQL (feature base-sessoes, T8; BASE-06, BASE-07, BASE-08)."""

from datetime import datetime

import pytest
from sqlalchemy import text

from app.coletor.fonte import ArquivoNfcapd
from app.coletor.pareamento import Completar, Fechamento, SessaoAberta, SessaoParcial, planejar
from app.repositories.sessao_repository import SessaoRepository

ROTEADOR, ORIGEM, NAT = "172.16.2.1", "100.64.0.10", "203.0.113.10"
CHAVE = (ROTEADOR, ORIGEM, NAT, 25600, 512)
SEM_TAMANHO = (ROTEADOR, ORIGEM, NAT, 25600, None)
SEM_ROTEADOR = (None, ORIGEM, NAT, 25600, 512)
OUTRA = (ROTEADOR, "100.64.0.11", NAT, 26112, 512)


def _t(h, m=0, s=0):
    return datetime(2026, 12, 9, h, m, s)


def _arq(minuto=0):
    carimbo = datetime(2026, 12, 9, 11, minuto)
    return ArquivoNfcapd(carimbo, f"/var/flows/rota/2026-12-09/11/nfcapd.{carimbo:%Y%m%d%H%M}")


def _ev(classe, ts, chave=CHAVE, proto=6):
    roteador, origem, nat, inicio, tamanho = chave
    evento = {
        "nat_event": f"NAT translation {classe}",
        "t_event": ts.isoformat(),
        "src4_addr": origem,
        "src4_xlt_ip": nat,
        "pblock_start": inicio,
        "proto": proto,
    }
    if roteador:
        evento["ip4_router"] = roteador
    if tamanho is not None:
        evento["pblock_size"] = tamanho
    return evento


def _inserir(banco, chave=CHAVE, status="aberta", abertura=None, fechamento=None, parcial=False, protocolo="TCP"):
    roteador, origem, nat, inicio, tamanho = chave
    with banco.begin() as cx:
        return cx.execute(
            text(
                "INSERT INTO sessoes (status, roteador, origem, ip_nat, bloco_inicio, bloco_tamanho, "
                "protocolo, abertura, fechamento, parcial) VALUES (:st, :r, :o, :n, :i, :t, :p, :a, :f, :pa) RETURNING id"
            ),
            {"st": status, "r": roteador, "o": origem, "n": nat, "i": inicio, "t": tamanho, "p": protocolo,
             "a": abertura, "f": fechamento, "pa": parcial},
        ).scalar_one()


def _sessoes(banco):
    with banco.connect() as cx:
        return cx.execute(
            text("SELECT id, status, abertura, fechamento, parcial, protocolo, arquivo_abertura, "
                 "arquivo_fechamento FROM sessoes ORDER BY id")
        ).all()


def _arquivos(banco):
    with banco.connect() as cx:
        return cx.execute(
            text("SELECT caminho, status, tentativas, erro, eventos, creates, deletes, parciais, "
                 "indefinidos FROM arquivos ORDER BY id")
        ).all()


@pytest.fixture
def repo(banco_sessoes):
    return SessaoRepository(banco_sessoes)


class TestTrava:
    def test_segunda_execucao_nao_pega_a_trava(self, repo):
        with repo.trava_coletor() as primeira:
            with repo.trava_coletor() as segunda:
                assert (primeira, segunda) == (True, False)

    def test_trava_e_liberada_ao_sair(self, repo):
        with repo.trava_coletor() as primeira:
            assert primeira
        with repo.trava_coletor() as de_novo:
            assert de_novo


class TestLeitura:
    def test_abertas_so_das_chaves_pedidas(self, repo, banco_sessoes):
        alvo = _inserir(banco_sessoes, abertura=_t(8))
        _inserir(banco_sessoes, chave=OUTRA, abertura=_t(8))
        _inserir(banco_sessoes, status="fechada", abertura=_t(7), fechamento=_t(7, 30))

        with repo.transacao() as cx:
            abertas = repo.abertas_por_chaves(cx, [CHAVE])

        assert abertas == {CHAVE: [SessaoAberta(id=alvo, abertura=_t(8), protocolo="TCP")]}

    def test_abertas_com_tamanho_e_roteador_nulos(self, repo, banco_sessoes):
        sem_tamanho = _inserir(banco_sessoes, chave=SEM_TAMANHO, abertura=_t(8))
        sem_roteador = _inserir(banco_sessoes, chave=SEM_ROTEADOR, abertura=_t(9))
        _inserir(banco_sessoes, abertura=_t(10))  # CHAVE completa: nao pode vir junto

        with repo.transacao() as cx:
            abertas = repo.abertas_por_chaves(cx, [SEM_TAMANHO, SEM_ROTEADOR])

        assert {k: [s.id for s in v] for k, v in abertas.items()} == {
            SEM_TAMANHO: [sem_tamanho],
            SEM_ROTEADOR: [sem_roteador],
        }

    def test_abertas_ficam_travadas_na_transacao(self, repo, banco_sessoes):
        _inserir(banco_sessoes, abertura=_t(8))

        with repo.transacao() as cx:
            repo.abertas_por_chaves(cx, [CHAVE])
            with banco_sessoes.connect() as outra:
                livres = outra.execute(
                    text("SELECT id FROM sessoes WHERE status = 'aberta' FOR UPDATE SKIP LOCKED")
                ).all()
        assert livres == []

    def test_sem_chaves_nao_consulta(self, repo):
        with repo.transacao() as cx:
            assert repo.abertas_por_chaves(cx, []) == {}
            assert repo.parciais_recentes(cx, [], _t(0)) == {}

    def test_parciais_so_das_chaves_e_da_janela(self, repo, banco_sessoes):
        recente = _inserir(banco_sessoes, status="fechada", fechamento=_t(11, 0, 30), parcial=True)
        _inserir(banco_sessoes, status="fechada", fechamento=_t(10), parcial=True)  # antes de desde
        _inserir(banco_sessoes, chave=OUTRA, status="fechada", fechamento=_t(11, 0, 30), parcial=True)
        _inserir(banco_sessoes, status="fechada", abertura=_t(9), fechamento=_t(11, 0, 30))  # nao parcial

        with repo.transacao() as cx:
            parciais = repo.parciais_recentes(cx, [CHAVE], _t(11))

        assert parciais == {CHAVE: [SessaoParcial(id=recente, fechamento=_t(11, 0, 30), protocolo="TCP")]}


class TestAplicar:
    def test_grava_novas_e_registra_o_arquivo(self, repo, banco_sessoes):
        plano = planejar([_ev("create", _t(11)), _ev("delete", _t(11, 2)), _ev("create", _t(11, 3), OUTRA)])

        with repo.transacao() as cx:
            arquivo_id = repo.aplicar(cx, _arq(), plano, duracao_ms=42)

        linhas = _sessoes(banco_sessoes)
        assert [(l.status, l.abertura, l.fechamento, l.parcial) for l in linhas] == [
            ("fechada", _t(11), _t(11, 2), False),
            ("aberta", _t(11, 3), None, False),
        ]
        assert (linhas[0].arquivo_abertura, linhas[0].arquivo_fechamento) == (arquivo_id, arquivo_id)
        assert (linhas[1].arquivo_abertura, linhas[1].arquivo_fechamento) == (arquivo_id, None)
        assert _arquivos(banco_sessoes) == [(_arq().caminho, "processado", 0, None, 3, 2, 1, 0, 0)]

    def test_fecha_aberta_antiga(self, repo, banco_sessoes):
        antiga = _inserir(banco_sessoes, abertura=_t(8), protocolo="0")

        with repo.transacao() as cx:
            arquivo_id = repo.aplicar(cx, _arq(), planejar([], {}), 1)
            plano = planejar([_ev("delete", _t(11), proto=17)], repo.abertas_por_chaves(cx, [CHAVE]))
            assert plano.fechamentos == [Fechamento(id=antiga, fechamento=_t(11), protocolo="UDP")]
            repo.aplicar(cx, _arq(5), plano, 1)

        (linha,) = _sessoes(banco_sessoes)
        assert (linha.status, linha.fechamento, linha.protocolo) == ("fechada", _t(11), "UDP")
        assert linha.arquivo_fechamento != arquivo_id

    def test_completa_parcial_vizinha(self, repo, banco_sessoes):
        parcial = _inserir(banco_sessoes, status="fechada", fechamento=_t(11, 0, 1), parcial=True)

        with repo.transacao() as cx:
            vizinhas = repo.parciais_recentes(cx, [CHAVE], _t(11))
            plano = planejar([_ev("create", _t(11))], {}, vizinhas)
            assert plano.completar == [Completar(id=parcial, abertura=_t(11), protocolo="TCP")]
            arquivo_id = repo.aplicar(cx, _arq(), plano, 1)

        (linha,) = _sessoes(banco_sessoes)
        assert (linha.status, linha.abertura, linha.fechamento, linha.parcial) == ("fechada", _t(11), _t(11, 0, 1), False)
        assert linha.arquivo_abertura == arquivo_id

    def test_falha_desfaz_sessoes_e_registro_do_arquivo(self, repo, banco_sessoes):
        antiga = _inserir(banco_sessoes, abertura=_t(8))

        with pytest.raises(RuntimeError):
            with repo.transacao() as cx:
                plano = planejar(
                    [_ev("create", _t(11), OUTRA), _ev("delete", _t(11, 1))],
                    repo.abertas_por_chaves(cx, [CHAVE]),
                )
                repo.aplicar(cx, _arq(), plano, 1)
                raise RuntimeError("queda no meio")

        assert _arquivos(banco_sessoes) == []
        assert [(l.id, l.status, l.fechamento) for l in _sessoes(banco_sessoes)] == [(antiga, "aberta", None)]

    def test_fechamento_nao_sobrescreve_sessao_ja_fechada(self, repo, banco_sessoes):
        from app.coletor.pareamento import Plano

        fechada = _inserir(banco_sessoes, status="fechada", abertura=_t(8), fechamento=_t(9))

        with repo.transacao() as cx:
            repo.aplicar(cx, _arq(), Plano(fechamentos=[Fechamento(id=fechada, fechamento=_t(11), protocolo="UDP")]), 1)

        (linha,) = _sessoes(banco_sessoes)
        assert (linha.status, linha.fechamento, linha.protocolo) == ("fechada", _t(9), "TCP")

    def test_completar_nao_sobrescreve_sessao_com_abertura(self, repo, banco_sessoes):
        from app.coletor.pareamento import Plano

        inteira = _inserir(banco_sessoes, status="fechada", abertura=_t(8), fechamento=_t(9))

        with repo.transacao() as cx:
            repo.aplicar(cx, _arq(), Plano(completar=[Completar(id=inteira, abertura=_t(7), protocolo="UDP")]), 1)

        (linha,) = _sessoes(banco_sessoes)
        assert (linha.abertura, linha.protocolo) == (_t(8), "TCP")

    def test_indefinida_sem_bloco_e_gravada(self, repo, banco_sessoes):
        plano = planejar([{"nat_event": "EVENT", "t_event": _t(11).isoformat()}])

        with repo.transacao() as cx:
            repo.aplicar(cx, _arq(), plano, 1)

        assert [(l.status, l.abertura) for l in _sessoes(banco_sessoes)] == [("indefinida", _t(11))]


class TestPendentesETentativas:
    def test_pendentes_tira_processados_e_falhou(self, repo, banco_sessoes):
        a, b, c, d = _arq(0), _arq(5), _arq(10), _arq(15)
        with repo.transacao() as cx:
            repo.aplicar(cx, a, planejar([]), 1)
        for _ in range(3):
            repo.registrar_tentativa(b, "nfdump falhou")
        repo.registrar_tentativa(c, "nfdump falhou")

        assert repo.pendentes([a, b, c, d]) == [c, d]
        assert repo.pendentes([]) == []

    def test_tentativa_vira_falhou_na_terceira(self, repo, banco_sessoes):
        arquivo = _arq()

        estados = [repo.registrar_tentativa(arquivo, f"erro {i}") for i in range(1, 4)]

        assert estados == ["erro", "erro", "falhou"]
        assert _arquivos(banco_sessoes)[0][1:4] == ("falhou", 3, "erro 3")

    def test_arquivo_com_erro_que_depois_passa_vira_processado(self, repo, banco_sessoes):
        arquivo = _arq()
        repo.registrar_tentativa(arquivo, "instavel")

        with repo.transacao() as cx:
            repo.aplicar(cx, arquivo, planejar([_ev("create", _t(11))]), 1)

        assert _arquivos(banco_sessoes)[0][1:4] == ("processado", 1, None)

    def test_ultimo_carimbo_so_dos_processados(self, repo):
        assert repo.ultimo_carimbo() is None
        with repo.transacao() as cx:
            repo.aplicar(cx, _arq(5), planejar([]), 1)
        repo.registrar_tentativa(_arq(10), "erro")

        assert repo.ultimo_carimbo() == _arq(5).carimbo


class TestCiclos:
    def test_ciclo_abre_e_fecha(self, repo, banco_sessoes):
        ciclo = repo.iniciar_ciclo()
        repo.encerrar_ciclo(ciclo, processados=3, pendentes=1, erro="servidor fora")

        with banco_sessoes.connect() as cx:
            linha = cx.execute(text("SELECT inicio, fim, processados, pendentes, erro FROM coletor_ciclos")).one()
        assert linha.inicio is not None and linha.fim >= linha.inicio
        assert (linha.processados, linha.pendentes, linha.erro) == (3, 1, "servidor fora")

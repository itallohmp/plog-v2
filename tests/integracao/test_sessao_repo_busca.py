"""Busca, resumo e cobertura no PostgreSQL (feature base-sessoes, T10; BASE-10, BASE-11, BASE-13)."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, text

from app.coletor.fonte import ArquivoNfcapd
from app.coletor.pareamento import planejar
from app.parsers.nat_session import correlacionar
from app.repositories.sessao_repository import (
    BaseIndisponivelError,
    Cobertura,
    ConsultaGrandeError,
    FiltroBase,
    SessaoRepository,
)
from app.services.flow_service import FlowService

ROTEADOR, NAT = "172.16.2.1", "203.0.113.10"
DIA_15 = [(datetime(2026, 11, 15), datetime(2026, 11, 16))]


def _d(mes, dia, h=0, m=0, s=0):
    return datetime(2026, mes, dia, h, m, s)


@pytest.fixture
def repo(banco_sessoes):
    return SessaoRepository(banco_sessoes)


@pytest.fixture
def inserir(banco_sessoes):
    def _inserir(status="fechada", abertura=None, fechamento=None, origem="100.64.0.10", nat=NAT,
                 roteador=ROTEADOR, bloco=(25600, 512, 26111), protocolo="TCP", parcial=False):
        inicio, tamanho, fim = bloco if bloco else (None, None, None)
        with banco_sessoes.begin() as cx:
            return cx.execute(
                text("INSERT INTO sessoes (status, roteador, origem, ip_nat, bloco_inicio, bloco_tamanho, bloco_fim, "
                     "protocolo, abertura, fechamento, parcial) VALUES (:st, :r, :o, :n, :bi, :bt, :bf, :p, :a, :f, :pa) "
                     "RETURNING id"),
                {"st": status, "r": roteador, "o": origem, "n": nat, "bi": inicio, "bt": tamanho, "bf": fim,
                 "p": protocolo, "a": abertura, "f": fechamento, "pa": parcial},
            ).scalar_one()
    return _inserir


def _ids(repo, filtro, offset=0, limite=1000):
    linhas, _ = repo.buscar(filtro, offset, limite)
    return [l.id for l in linhas]


class TestJanela:
    def test_caso_do_oficio_aberta_em_outubro_fechada_em_novembro(self, repo, inserir):
        alvo = inserir(abertura=_d(10, 10, 8), fechamento=_d(11, 20, 17))

        linhas, total = repo.buscar(FiltroBase(DIA_15, ip=NAT, porta=25700), 0, 100)

        assert total == 1
        (linha,) = linhas
        assert (linha.id, linha.abertura, linha.fechamento) == (alvo, _d(10, 10, 8), _d(11, 20, 17))
        assert (linha.origem, linha.ip_nat, linha.roteador) == ("100.64.0.10", NAT, ROTEADOR)
        assert (linha.bloco_inicio, linha.bloco_fim, linha.protocolo) == (25600, 26111, "TCP")

    def test_fechada_antes_e_aberta_depois_nao_aparecem(self, repo, inserir):
        inserir(abertura=_d(11, 14, 10), fechamento=_d(11, 14, 23, 59, 59))
        inserir(status="aberta", abertura=_d(11, 16, 0, 0, 0))

        assert _ids(repo, FiltroBase(DIA_15)) == []

    def test_aberta_sem_fechamento_aparece_em_qualquer_janela_posterior(self, repo, inserir):
        aberta = inserir(status="aberta", abertura=_d(6, 1))

        assert _ids(repo, FiltroBase(DIA_15)) == [aberta]
        assert _ids(repo, FiltroBase([(_d(5, 31), _d(6, 1))])) == []  # termina quando ela abre

    def test_bordas_da_janela(self, repo, inserir):
        termina_no_inicio = inserir(abertura=_d(11, 14), fechamento=_d(11, 15))
        comeca_no_fim = inserir(abertura=_d(11, 16), fechamento=_d(11, 17))

        assert _ids(repo, FiltroBase(DIA_15)) == [termina_no_inicio]
        assert comeca_no_fim not in _ids(repo, FiltroBase(DIA_15))

    def test_parcial_aparece_quando_o_fechamento_cai_na_janela_ou_depois(self, repo, inserir):
        dentro = inserir(fechamento=_d(11, 15, 12), parcial=True)
        depois = inserir(fechamento=_d(11, 30), parcial=True)
        inserir(fechamento=_d(11, 14, 23), parcial=True)  # antes

        assert _ids(repo, FiltroBase(DIA_15)) == [dentro, depois]

    def test_indefinida_e_um_instante(self, repo, inserir):
        # AD-008: so aparece na janela que contem o seu horario.
        hoje = inserir(status="indefinida", abertura=_d(11, 15, 9), fechamento=_d(11, 15, 9))
        inserir(status="indefinida", abertura=_d(11, 14, 9), fechamento=_d(11, 14, 9))
        inserir(status="indefinida")  # sem horario: fora de qualquer busca

        assert _ids(repo, FiltroBase(DIA_15)) == [hoje]

    def test_varios_trechos(self, repo, inserir):
        manha = inserir(abertura=_d(11, 15, 9), fechamento=_d(11, 15, 9, 30))
        inserir(abertura=_d(11, 15, 12), fechamento=_d(11, 15, 12, 30))  # entre os trechos
        noite = inserir(abertura=_d(11, 15, 22), fechamento=_d(11, 15, 22, 5))
        trechos = [(_d(11, 15, 9), _d(11, 15, 10)), (_d(11, 15, 22), _d(11, 15, 23))]

        assert _ids(repo, FiltroBase(trechos)) == [manha, noite]


class TestFiltros:
    def test_ip_casa_origem_nat_ou_roteador(self, repo, inserir):
        por_origem = inserir(abertura=_d(11, 15, 1), fechamento=_d(11, 15, 2), origem="100.64.0.99")
        por_nat = inserir(abertura=_d(11, 15, 3), fechamento=_d(11, 15, 4), nat="100.64.0.99")
        por_roteador = inserir(abertura=_d(11, 15, 5), fechamento=_d(11, 15, 6), roteador="100.64.0.99")
        inserir(abertura=_d(11, 15, 7), fechamento=_d(11, 15, 8))

        assert _ids(repo, FiltroBase(DIA_15, ip="100.64.0.99")) == [por_origem, por_nat, por_roteador]

    def test_porta_dentro_do_bloco_e_nao_fora(self, repo, inserir):
        sid = inserir(abertura=_d(11, 15, 1), fechamento=_d(11, 15, 2))

        assert _ids(repo, FiltroBase(DIA_15, porta=25600)) == [sid]
        assert _ids(repo, FiltroBase(DIA_15, porta=26111)) == [sid]
        assert _ids(repo, FiltroBase(DIA_15, porta=25599)) == []
        assert _ids(repo, FiltroBase(DIA_15, porta=26112)) == []

    def test_porta_nao_casa_sessao_sem_bloco(self, repo, inserir):
        inserir(status="indefinida", abertura=_d(11, 15, 1), fechamento=_d(11, 15, 1), bloco=None)

        assert _ids(repo, FiltroBase(DIA_15, porta=80)) == []

    def test_protocolo_e_estado_compoem_por_e(self, repo, inserir):
        tcp_fechada = inserir(abertura=_d(11, 15, 1), fechamento=_d(11, 15, 2))
        udp_fechada = inserir(abertura=_d(11, 15, 3), fechamento=_d(11, 15, 4), protocolo="UDP")
        tcp_aberta = inserir(status="aberta", abertura=_d(11, 15, 5))

        assert _ids(repo, FiltroBase(DIA_15, protocolos=["TCP"])) == [tcp_fechada, tcp_aberta]
        assert _ids(repo, FiltroBase(DIA_15, estados=["fechada"])) == [tcp_fechada, udp_fechada]
        assert _ids(repo, FiltroBase(DIA_15, protocolos=["TCP"], estados=["fechada"])) == [tcp_fechada]
        assert _ids(repo, FiltroBase(DIA_15, protocolos=["TCP", "UDP"], estados=["aberta", "fechada"])) == [
            tcp_fechada, udp_fechada, tcp_aberta,
        ]


class TestOrdemEPaginacao:
    def test_ordem_pelo_inicio_conhecido_e_pagina(self, repo, inserir):
        c = inserir(abertura=_d(11, 15, 3), fechamento=_d(11, 15, 4))
        parcial_cedo = inserir(fechamento=_d(11, 15, 2), parcial=True)
        antiga = inserir(status="aberta", abertura=_d(10, 1))
        empate_a = inserir(abertura=_d(11, 15, 5), fechamento=_d(11, 15, 6))
        empate_b = inserir(abertura=_d(11, 15, 5), fechamento=_d(11, 15, 7))

        assert _ids(repo, FiltroBase(DIA_15)) == [antiga, parcial_cedo, c, empate_a, empate_b]
        pagina, total = repo.buscar(FiltroBase(DIA_15), 2, 2)
        assert ([l.id for l in pagina], total) == ([c, empate_a], 5)
        fora, total = repo.buscar(FiltroBase(DIA_15), 10, 2)
        assert (fora, total) == ([], 5)


class TestResumo:
    def test_resumo_igual_ao_da_tela_para_o_mesmo_conjunto(self, repo, banco_sessoes):
        def ev(classe, ts, origem="100.64.0.10", bloco=25600, proto=6):
            return {"nat_event": f"NAT translation {classe}", "t_event": ts, "ip4_router": ROTEADOR,
                    "src4_addr": origem, "src4_xlt_ip": NAT, "pblock_start": bloco, "pblock_size": 512, "proto": proto}

        eventos = [
            ev("create", "2026-11-15T01:00:00"), ev("delete", "2026-11-15T01:10:00"),
            ev("create", "2026-11-15T02:00:00", proto=0), ev("delete", "2026-11-15T02:00:30", proto=17),
            ev("create", "2026-11-15T03:00:00", origem="100.64.0.11", proto=1),
            ev("delete", "2026-11-15T04:00:00", origem="100.64.0.12", bloco=30000),
            {"type": "EVENT", "t_event": "2026-11-15T05:00:00", "src4_addr": "100.64.0.13", "proto": 6},
        ]
        with repo.transacao() as cx:
            repo.aplicar(cx, ArquivoNfcapd(_d(11, 15), "/x/nfcapd.202611150000"), planejar(eventos), 1)

        esperado = FlowService._resumir(correlacionar(eventos).sessoes)

        assert repo.resumo(FiltroBase(DIA_15)) == esperado
        assert esperado.total == 5 and esperado.duracao_media_segundos == 315.0  # conferencia do oraculo

    def test_resumo_vazio(self, repo):
        resumo = repo.resumo(FiltroBase(DIA_15))
        assert (resumo.total, resumo.duracao_media, resumo.por_protocolo) == (0, None, {})


class TestCobertura:
    def test_sem_arquivos_nao_ha_cobertura(self, repo):
        assert repo.cobertura() is None

    def test_do_carimbo_mais_antigo_ao_fim_do_mais_recente(self, repo):
        with repo.transacao() as cx:
            for carimbo in (_d(11, 15, 10), _d(11, 15, 10, 5), _d(11, 1)):
                repo.aplicar(cx, ArquivoNfcapd(carimbo, f"/x/nfcapd.{carimbo:%Y%m%d%H%M}"), planejar([]), 1)
        repo.registrar_tentativa(ArquivoNfcapd(_d(11, 20), "/x/nfcapd.202611200000"), "erro")

        assert repo.cobertura() == Cobertura(inicio=_d(11, 1), fim=_d(11, 15, 10, 10))


class TestErros:
    def test_consulta_que_passa_do_tempo_vira_consulta_grande(self, banco_sessoes):
        lento = SessaoRepository(banco_sessoes, timeout_s=0.05)

        with pytest.raises(ConsultaGrandeError):
            with lento._leitura() as cx:
                cx.execute(text("SELECT pg_sleep(1)"))

    def test_timeout_vale_so_para_a_transacao(self, banco_sessoes, repo):
        lento = SessaoRepository(banco_sessoes, timeout_s=0.05)
        with pytest.raises(ConsultaGrandeError):
            with lento._leitura() as cx:
                cx.execute(text("SELECT pg_sleep(1)"))

        with banco_sessoes.connect() as cx:
            assert cx.execute(text("SHOW statement_timeout")).scalar_one() == "0"

    def test_banco_fora_vira_base_indisponivel(self):
        fora = SessaoRepository(create_engine("postgresql+psycopg://plog:x@127.0.0.1:1/nada", connect_args={"connect_timeout": 2}))

        with pytest.raises(BaseIndisponivelError):
            fora.buscar(FiltroBase(DIA_15), 0, 10)
        with pytest.raises(BaseIndisponivelError):
            fora.cobertura()

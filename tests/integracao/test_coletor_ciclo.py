"""Ciclo do coletor com fonte local e PostgreSQL (feature base-sessoes, T9; BASE-01 a BASE-09)."""

import json
import logging
from datetime import datetime

import pytest
from sqlalchemy import text

from app.coletor import __main__ as cli
from app.coletor.ciclo import coletar
from app.coletor.fonte import FonteIndisponivelError, FonteLocal
from app.core import config
from app.repositories.sessao_repository import SessaoRepository

ROTEADOR, NAT = "172.16.2.1", "203.0.113.10"
A = ("100.64.0.10", 25600)
B = ("100.64.0.11", 26112)


def _ev(classe, ts, assinante=A, proto=6):
    origem, bloco = assinante
    return {
        "type": "EVENT",
        "nat_event": f"NAT translation {classe}",
        "t_event": ts,
        "ip4_router": ROTEADOR,
        "src4_addr": origem,
        "src4_xlt_ip": NAT,
        "pblock_start": bloco,
        "pblock_size": 512,
        "pblock_end": 0,
        "proto": proto,
    }


def _gravar(raiz, carimbo, eventos=None, conteudo=None):
    """Grava <raiz>/<dia>/<hh>/nfcapd.<carimbo>.json; carimbo = 'AAAAMMDDhhmm'."""
    dia = f"{carimbo[0:4]}-{carimbo[4:6]}-{carimbo[6:8]}"
    pasta = raiz / dia / carimbo[8:10]
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / f"nfcapd.{carimbo}.json"
    caminho.write_text(conteudo if conteudo is not None else json.dumps(eventos or []), encoding="utf-8")
    return caminho


def _sessoes(banco):
    with banco.connect() as cx:
        return cx.execute(
            text("SELECT status, host(origem) AS origem, abertura, fechamento, parcial, protocolo, "
                 "arquivo_abertura, arquivo_fechamento FROM sessoes ORDER BY id")
        ).all()


def _arquivos(banco):
    with banco.connect() as cx:
        return cx.execute(text("SELECT caminho, carimbo, status, tentativas FROM arquivos ORDER BY id")).all()


@pytest.fixture
def repo(banco_sessoes):
    return SessaoRepository(banco_sessoes)


@pytest.fixture
def fonte(tmp_path):
    return FonteLocal(tmp_path, prefixo="nfcapd")


class TestCargaInicial:
    def test_tres_dias_em_ordem_e_sessao_que_atravessa_os_dias(self, tmp_path, fonte, repo, banco_sessoes):
        _gravar(tmp_path, "202612091500", [_ev("delete", "2026-12-09T15:00:01.000")])
        _gravar(tmp_path, "202612081200", [_ev("create", "2026-12-08T12:00:00.000", B), _ev("delete", "2026-12-08T12:30:00.000", B)])
        _gravar(tmp_path, "202612071000", [_ev("create", "2026-12-07T10:00:00.500")])

        resultado = coletar(fonte, repo)

        assert (resultado.processados, resultado.pendentes, resultado.falha) == (3, 0, None)
        assert [a.carimbo for a in _arquivos(banco_sessoes)] == [
            datetime(2026, 12, 7, 10), datetime(2026, 12, 8, 12), datetime(2026, 12, 9, 15),
        ]
        assert [(s.status, s.origem, s.abertura, s.fechamento, s.parcial) for s in _sessoes(banco_sessoes)] == [
            ("fechada", A[0], datetime(2026, 12, 7, 10, 0, 0, 500000), datetime(2026, 12, 9, 15, 0, 1), False),
            ("fechada", B[0], datetime(2026, 12, 8, 12), datetime(2026, 12, 8, 12, 30), False),
        ]

    def test_rodar_de_novo_nao_muda_nada(self, tmp_path, fonte, repo, banco_sessoes):
        _gravar(tmp_path, "202612091100", [_ev("create", "2026-12-09T11:00:00"), _ev("delete", "2026-12-09T11:01:00", B)])
        coletar(fonte, repo)
        antes = (_sessoes(banco_sessoes), _arquivos(banco_sessoes))

        resultado = coletar(fonte, repo)

        assert (resultado.processados, resultado.falha) == (0, None)
        assert (_sessoes(banco_sessoes), _arquivos(banco_sessoes)) == antes

    def test_arquivo_novo_no_ciclo_seguinte_fecha_a_aberta(self, tmp_path, fonte, repo, banco_sessoes):
        _gravar(tmp_path, "202612091100", [_ev("create", "2026-12-09T11:00:00")])
        coletar(fonte, repo)
        _gravar(tmp_path, "202612091105", [_ev("delete", "2026-12-09T11:06:00")])

        assert coletar(fonte, repo).processados == 1
        assert [(s.status, s.fechamento) for s in _sessoes(banco_sessoes)] == [("fechada", datetime(2026, 12, 9, 11, 6))]


class TestParcialVizinhaEntreArquivos:
    def test_caso_real_da_t0(self, tmp_path, fonte, repo, banco_sessoes):
        # O delete chegou a tempo (arquivo ...1055); o create, atrasado (...1100).
        _gravar(tmp_path, "202612091055", [_ev("delete", "2026-12-09T10:59:59.800")])
        _gravar(tmp_path, "202612091100", [_ev("create", "2026-12-09T10:59:59.500")])

        coletar(fonte, repo)

        (sessao,) = _sessoes(banco_sessoes)
        assert (sessao.status, sessao.abertura, sessao.fechamento, sessao.parcial) == (
            "fechada", datetime(2026, 12, 9, 10, 59, 59, 500000), datetime(2026, 12, 9, 10, 59, 59, 800000), False,
        )
        assert sessao.arquivo_abertura != sessao.arquivo_fechamento

    def test_com_aberta_antiga_da_chave_nao_completa(self, tmp_path, fonte, repo, banco_sessoes):
        # A aberta antiga nao aparece em nenhum delete do arquivo do create: o
        # ciclo precisa busca-la mesmo assim, senao a parcial seria completada.
        with banco_sessoes.begin() as cx:
            for status, abertura, fechamento, parcial in (
                ("aberta", datetime(2026, 12, 9, 9), None, False),
                ("fechada", None, datetime(2026, 12, 9, 11, 0, 1), True),
            ):
                cx.execute(
                    text("INSERT INTO sessoes (status, roteador, origem, ip_nat, bloco_inicio, bloco_tamanho, "
                         "protocolo, abertura, fechamento, parcial) VALUES (:s, :r, :o, :n, :i, 512, 'TCP', :a, :f, :p)"),
                    {"s": status, "r": ROTEADOR, "o": A[0], "n": NAT, "i": A[1], "a": abertura, "f": fechamento, "p": parcial},
                )
        _gravar(tmp_path, "202612091100", [_ev("create", "2026-12-09T11:00:00")])

        coletar(fonte, repo)

        assert sorted((s.status, s.parcial) for s in _sessoes(banco_sessoes)) == [
            ("aberta", False), ("aberta", False), ("fechada", True),
        ]


class TestFalhas:
    def _tres_arquivos(self, raiz, conteudo_do_meio="{quebrado"):
        _gravar(raiz, "202612091100", [_ev("create", "2026-12-09T11:00:00")])
        _gravar(raiz, "202612091105", conteudo=conteudo_do_meio)
        _gravar(raiz, "202612091110", [_ev("delete", "2026-12-09T11:11:00")])

    def test_arquivo_ilegivel_para_o_ciclo_e_conta_tentativa(self, tmp_path, fonte, repo, banco_sessoes):
        self._tres_arquivos(tmp_path)

        resultado = coletar(fonte, repo)

        assert resultado.processados == 1 and "nfcapd.202612091105" in resultado.falha
        assert [(a.carimbo.minute, a.status, a.tentativas) for a in _arquivos(banco_sessoes)] == [
            (0, "processado", 0), (5, "erro", 1),
        ]
        assert [s.status for s in _sessoes(banco_sessoes)] == ["aberta"]  # o delete do 3o nao entrou

    def test_na_terceira_falha_vira_falhou_e_o_ciclo_seguinte_segue(self, tmp_path, fonte, repo, banco_sessoes):
        self._tres_arquivos(tmp_path)

        for _ in range(3):
            coletar(fonte, repo)
        assert [(a.carimbo.minute, a.status, a.tentativas) for a in _arquivos(banco_sessoes)] == [
            (0, "processado", 0), (5, "falhou", 3),
        ]

        resultado = coletar(fonte, repo)

        assert (resultado.processados, resultado.falha) == (1, None)
        assert [(s.status, s.fechamento) for s in _sessoes(banco_sessoes)] == [("fechada", datetime(2026, 12, 9, 11, 11))]

    def test_fonte_fora_do_ar_nao_grava_nem_conta_tentativa(self, tmp_path, fonte, repo, banco_sessoes):
        self._tres_arquivos(tmp_path, conteudo_do_meio="[]")

        class FonteQueCai:
            def listar(self, desde=None):
                return fonte.listar(desde)

            def ler(self, arquivo):
                raise FonteIndisponivelError("ssh caiu")

        resultado = coletar(FonteQueCai(), repo)

        assert (resultado.processados, resultado.falha) == (0, "ssh caiu")
        assert _arquivos(banco_sessoes) == [] and _sessoes(banco_sessoes) == []

    def test_fonte_fora_do_ar_ao_listar(self, tmp_path, repo, banco_sessoes):
        resultado = coletar(FonteLocal(tmp_path / "nao-existe", prefixo="nfcapd"), repo)

        assert resultado.processados == 0 and "nao encontrada" in resultado.falha
        assert _arquivos(banco_sessoes) == []


class TestLimitesETrava:
    def test_max_arquivos_limita_a_execucao(self, tmp_path, fonte, repo, banco_sessoes):
        for minuto in ("00", "05", "10"):
            _gravar(tmp_path, f"2026120911{minuto}", [])

        resultado = coletar(fonte, repo, max_arquivos=2)

        assert (resultado.processados, resultado.pendentes) == (2, 1)
        assert coletar(fonte, repo, max_arquivos=2).processados == 1

    def test_segundo_coletor_com_a_trava_ocupada_nao_processa(self, tmp_path, fonte, repo, banco_sessoes):
        _gravar(tmp_path, "202612091100", [_ev("create", "2026-12-09T11:00:00")])

        with repo.trava_coletor():
            resultado = coletar(fonte, repo)

        assert resultado.travado and resultado.processados == 0 and resultado.falha is None
        assert _arquivos(banco_sessoes) == []

    def test_registra_o_ciclo(self, tmp_path, fonte, repo, banco_sessoes):
        _gravar(tmp_path, "202612091100", [])
        coletar(fonte, repo)

        with banco_sessoes.connect() as cx:
            ciclo = cx.execute(text("SELECT fim, processados, pendentes, erro FROM coletor_ciclos")).one()
        assert ciclo.fim is not None and (ciclo.processados, ciclo.pendentes, ciclo.erro) == (1, 0, None)


class TestLog:
    def test_log_por_arquivo(self, tmp_path, fonte, repo, banco_sessoes, caplog):
        _gravar(tmp_path, "202612091100", [
            _ev("create", "2026-12-09T11:00:00"),
            _ev("delete", "2026-12-09T11:01:00"),
            _ev("delete", "2026-12-09T11:02:00", B),
            {"type": "EVENT", "t_event": "2026-12-09T11:03:00"},
        ])

        with caplog.at_level(logging.INFO, logger="plog.coletor"):
            coletar(fonte, repo)

        (linha,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("arquivo=")]
        assert "nfcapd.202612091100.json" in linha
        assert "eventos=4 creates=1 deletes=2 parciais=1 indefinidos=1 duracao_ms=" in linha


class TestLinhaDeComando:
    @pytest.fixture
    def ambiente(self, tmp_path, url_sessoes, monkeypatch):
        monkeypatch.setattr(config, "FLOW_LOCAL_PATH", str(tmp_path))
        monkeypatch.setattr(config, "FLOW_NFCAPD_PREFIX", "nfcapd")
        monkeypatch.setattr(config, "SESSOES_DATABASE_URL", url_sessoes)
        return tmp_path

    def test_coletar_pela_linha_de_comando(self, ambiente, banco_sessoes):
        for minuto in ("00", "05", "10"):
            _gravar(ambiente, f"2026120911{minuto}", [])

        assert cli.main(["coletar", "--max-arquivos", "2"]) == 0
        assert len(_arquivos(banco_sessoes)) == 2

    def test_trava_ocupada_sai_zero(self, ambiente, repo, banco_sessoes):
        _gravar(ambiente, "202612091100", [])

        with repo.trava_coletor():
            assert cli.main(["coletar"]) == 0
        assert _arquivos(banco_sessoes) == []

    def test_falha_sai_um(self, ambiente, banco_sessoes):
        _gravar(ambiente, "202612091100", conteudo="{quebrado")

        assert cli.main(["coletar"]) == 1

    def test_max_arquivos_invalido_e_recusado(self, ambiente):
        with pytest.raises(SystemExit):
            cli.main(["coletar", "--max-arquivos", "0"])

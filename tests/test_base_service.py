"""Servico da busca na base com o repositorio simulado (feature base-sessoes, T12; BASE-10, BASE-12, BASE-13)."""

from datetime import date, datetime
from unittest.mock import MagicMock

import pytest

from app.core import config
from app.repositories.flow_repository import FlowNotFoundError, FlowRepository
from app.repositories.sessao_repository import Cobertura, LinhaAnomalia, LinhaSessao, SessaoRepository
from app.schemas.flow import FlowQuery, FlowResumo
from app.services.base_service import BaseSessoesService

DIA = date(2026, 11, 15)
COBERTURA = Cobertura(inicio=datetime(2026, 1, 1), fim=datetime(2026, 12, 9, 10, 5))


def _linha(id=1, status="fechada", abertura=datetime(2026, 10, 10, 8), fechamento=datetime(2026, 11, 20, 17),
           parcial=False, bloco=(25600, 512, 26111), protocolo="TCP"):
    inicio, tamanho, fim = bloco if bloco else (None, None, None)
    return LinhaSessao(id=id, status=status, roteador="172.16.2.1", origem="100.64.0.10", ip_nat="203.0.113.10",
                       bloco_inicio=inicio, bloco_tamanho=tamanho, bloco_fim=fim, protocolo=protocolo,
                       abertura=abertura, fechamento=fechamento, parcial=parcial)


def _anomalia(origem, pico, abertas=0):
    return LinhaAnomalia(origem=origem, nat="203.0.113.10", roteador="172.16.2.1",
                         por_protocolo={"TCP": (abertas, pico), "UDP": (0, 1)}, total_abertas=abertas, total_pico=pico)


@pytest.fixture
def repo():
    repo = MagicMock(spec=SessaoRepository)
    repo.cobertura.return_value = COBERTURA
    repo.buscar.return_value = ([], 0)
    repo.resumo.return_value = FlowResumo()
    repo.anomalias.return_value = []
    repo.intervalos_da_origem.return_value = []
    return repo


@pytest.fixture
def servico(repo):
    return BaseSessoesService(repo)


@pytest.fixture(autouse=True)
def sem_nfdump(monkeypatch):
    """Qualquer chamada ao caminho antigo derruba o teste."""
    def proibido(*args, **kwargs):
        raise AssertionError("o servico da base chamou o FlowRepository")

    for nome in ("_connect", "fetch_raw_flows", "fetch_flows_por_chave", "_run_nfdump", "_exec_nfdump"):
        monkeypatch.setattr(FlowRepository, nome, proibido)  # raising=True: nome sumido derruba o teste


class TestRegistros:
    def test_linha_vira_sessao_com_abertura_fechamento_duracao_e_bloco(self, servico, repo):
        repo.buscar.return_value = ([_linha()], 1)

        resposta = servico.buscar_flows(FlowQuery(data=DIA, ip="203.0.113.10", porta=25700))

        (registro,) = resposta.registros
        assert (registro.status, registro.abertura, registro.fechamento) == (
            "fechada", "2026-10-10T08:00:00", "2026-11-20T17:00:00",
        )
        assert registro.duracao_segundos == 41 * 86400 + 9 * 3600
        assert registro.duracao and registro.duracao != "-"
        assert (registro.bloco_portas, registro.protocolo, registro.origem, registro.nat, registro.roteador) == (
            "25600-26111", "TCP", "100.64.0.10", "203.0.113.10", "172.16.2.1",
        )
        assert (registro.data, registro.eventos, registro.parcial, registro.verificado_ate) == (
            "2026-10-10T08:00:00", 2, False, None,
        )

    def test_aberta_recebe_verificado_ate_igual_a_base_atualizada_ate(self, servico, repo):
        repo.buscar.return_value = ([_linha(status="aberta", fechamento=None)], 1)

        resposta = servico.buscar_flows(FlowQuery(data=DIA))

        (registro,) = resposta.registros
        assert resposta.base_atualizada_ate == "2026-12-09T10:05:00"
        assert registro.verificado_ate == resposta.base_atualizada_ate
        assert (registro.fechamento, registro.duracao_segundos, registro.eventos) == (None, None, 1)

    def test_parcial_comeca_pelo_fechamento(self, servico, repo):
        repo.buscar.return_value = ([_linha(abertura=None, parcial=True)], 1)

        (registro,) = servico.buscar_flows(FlowQuery(data=DIA)).registros

        assert (registro.data, registro.abertura, registro.parcial, registro.duracao_segundos) == (
            "2026-11-20T17:00:00", None, True, None,
        )

    def test_indefinida_sai_sem_fechamento_nem_duracao(self, servico, repo):
        # AD-008: gravada com fechamento = abertura, exibida como hoje.
        instante = datetime(2026, 11, 15, 9)
        repo.buscar.return_value = ([_linha(status="indefinida", abertura=instante, fechamento=instante, bloco=None)], 1)

        (registro,) = servico.buscar_flows(FlowQuery(data=DIA)).registros

        assert (registro.status, registro.abertura, registro.fechamento, registro.duracao, registro.bloco_portas) == (
            "indefinida", "2026-11-15T09:00:00", None, None, "",
        )

    def test_bloco_de_uma_porta(self, servico, repo):
        repo.buscar.return_value = ([_linha(bloco=(80, None, 80))], 1)

        assert servico.buscar_flows(FlowQuery(data=DIA)).registros[0].bloco_portas == "80"


class TestFiltroEPagina:
    def test_filtro_e_pagina_vao_para_o_repositorio(self, servico, repo):
        repo.buscar.return_value = ([], 250)
        query = FlowQuery(data=DIA, data_fim=date(2026, 11, 16), ip="203.0.113.10", porta=25700,
                          protocolo=["tcp", "udp"], status=["fechada"], hora_de=9, hora_ate=10,
                          pagina=3, tamanho_pagina=100)

        resposta = servico.buscar_flows(query)

        filtro, offset, limite = repo.buscar.call_args.args
        assert filtro.trechos == [
            (datetime(2026, 11, 15, 9), datetime(2026, 11, 15, 11)),
            (datetime(2026, 11, 16, 9), datetime(2026, 11, 16, 11)),
        ]
        assert (filtro.ip, filtro.porta, filtro.protocolos, filtro.estados) == (
            "203.0.113.10", 25700, ["TCP", "UDP"], ["fechada"],
        )
        assert (offset, limite) == (200, 100)
        assert (resposta.total, resposta.pagina, resposta.total_paginas) == (250, 3, 3)
        assert resposta.data == "2026-11-15 a 2026-11-16"
        assert repo.resumo.call_args.args == (filtro,)

    def test_sem_resultado_responde_vazio(self, servico):
        resposta = servico.buscar_flows(FlowQuery(data=DIA))

        assert (resposta.total, resposta.total_paginas, resposta.registros) == (0, 1, [])


class TestCobertura:
    @pytest.mark.parametrize("dia", [date(2025, 12, 31), date(2026, 12, 10)])
    def test_janela_toda_fora_da_cobertura_e_404(self, servico, repo, dia):
        with pytest.raises(FlowNotFoundError, match="Sem dados processados"):
            servico.buscar_flows(FlowQuery(data=dia))
        repo.buscar.assert_not_called()

    def test_base_vazia_e_404(self, servico, repo):
        repo.cobertura.return_value = None

        with pytest.raises(FlowNotFoundError):
            servico.buscar_flows(FlowQuery(data=DIA))

    @pytest.mark.parametrize("metodo", ["anomalias", "serie"])
    def test_404_vale_para_ranking_e_serie(self, servico, metodo):
        query = FlowQuery(data=date(2027, 1, 5), ip="100.64.0.10")
        with pytest.raises(FlowNotFoundError):
            if metodo == "anomalias":
                servico.detectar_anomalias(query)
            else:
                servico.serie_ip(query, "100.64.0.10")

    def test_janela_que_passa_da_base_traz_aviso(self, servico):
        resposta = servico.buscar_flows(FlowQuery(data=date(2026, 12, 9)))

        assert resposta.aviso == "Periodo depois de 09/12/2026 10:05 ainda nao processado."

    def test_janela_dentro_da_base_sem_aviso(self, servico):
        assert servico.buscar_flows(FlowQuery(data=DIA)).aviso is None

    def test_janela_que_termina_no_fim_da_base_sem_aviso(self, servico, repo):
        repo.cobertura.return_value = Cobertura(inicio=datetime(2026, 1, 1), fim=datetime(2026, 11, 16))

        assert servico.buscar_flows(FlowQuery(data=DIA)).aviso is None


class TestRanking:
    def test_dashboard_com_piso_limiar_e_top_10(self, servico, repo, monkeypatch):
        monkeypatch.setattr(config, "ANOMALIA_LIMIAR", 6)
        monkeypatch.setattr(config, "ANOMALIA_RANKING_MIN", 2)
        repo.anomalias.return_value = [_anomalia(f"100.64.0.{n}", 20 - n) for n in range(12)]

        anomalias = servico.buscar_flows(FlowQuery(data=DIA)).anomalias

        assert repo.anomalias.call_args.args[1] == 2
        assert (anomalias.limiar, len(anomalias.itens)) == (6, 10)
        assert anomalias.total_ips == 12  # todos com pico >= 6 (20..9)
        primeiro = anomalias.itens[0]
        assert (primeiro.origem, primeiro.total_pico, primeiro.tcp.pico, primeiro.udp.pico, primeiro.icmp.pico) == (
            "100.64.0.0", 20, 20, 1, 0,
        )

    def test_dashboard_conta_so_os_flagrantes(self, servico, repo, monkeypatch):
        monkeypatch.setattr(config, "ANOMALIA_LIMIAR", 6)
        monkeypatch.setattr(config, "ANOMALIA_RANKING_MIN", 2)
        repo.anomalias.return_value = [_anomalia("100.64.0.1", 7), _anomalia("100.64.0.2", 3, abertas=6),
                                       _anomalia("100.64.0.3", 2)]

        assert servico.buscar_flows(FlowQuery(data=DIA)).anomalias.total_ips == 2

    def test_piso_nunca_passa_do_limiar(self, servico, repo, monkeypatch):
        monkeypatch.setattr(config, "ANOMALIA_LIMIAR", 1)
        monkeypatch.setattr(config, "ANOMALIA_RANKING_MIN", 2)

        servico.buscar_flows(FlowQuery(data=DIA))

        assert repo.anomalias.call_args.args[1] == 1

    def test_detectar_anomalias_usa_o_limiar_e_o_top_n(self, servico, repo):
        repo.anomalias.return_value = [_anomalia(f"100.64.0.{n}", 9) for n in range(5)]

        resposta = servico.detectar_anomalias(FlowQuery(data=DIA), limiar=8, top_n=3)

        assert repo.anomalias.call_args.args[1] == 8
        assert (resposta.limiar, resposta.total_ips, len(resposta.itens)) == (8, 5, 3)


class TestSerie:
    def test_serie_no_mesmo_formato_e_pico_dos_intervalos(self, servico, repo, monkeypatch):
        monkeypatch.setattr(config, "ANOMALIA_LIMIAR", 6)
        repo.intervalos_da_origem.return_value = [
            (datetime(2026, 11, 15, 1), datetime(2026, 11, 15, 3), "TCP"),
            (datetime(2026, 11, 15, 2), None, "UDP"),
        ]

        serie = servico.serie_ip(FlowQuery(data=DIA, ip="100.64.0.10"), "100.64.0.10")

        assert repo.intervalos_da_origem.call_args.args[1] == "100.64.0.10"
        assert (serie.ip, serie.data, serie.limiar, serie.truncada) == ("100.64.0.10", "2026-11-15", 6, False)
        assert (serie.pico.total, serie.pico.instante) == (2, "2026-11-15T02:00:00")
        assert [(p.t, p.total, p.tcp, p.udp) for p in serie.pontos] == [
            ("2026-11-15T01:00:00", 1, 1, 0),
            ("2026-11-15T02:00:00", 2, 1, 1),
            ("2026-11-15T03:00:00", 1, 0, 1),
        ]
        assert (serie.inicio, serie.fim) == ("2026-11-15T01:00:00", "2026-11-15T03:00:00")

    def test_serie_vazia(self, servico):
        serie = servico.serie_ip(FlowQuery(data=DIA), "100.64.0.10")

        assert (serie.pontos, serie.pico.total, serie.inicio) == ([], 0, None)

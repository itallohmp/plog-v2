"""Rotas de flows escolhendo a fonte (feature base-sessoes, T13; BASE-14, BASE-10, BASE-12)."""

from datetime import datetime
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.routes import flows
from app.core import config
from app.core.security import verificar_token_acesso
from app.repositories.flow_repository import FlowRepository
from app.repositories.sessao_repository import (
    BaseIndisponivelError,
    Cobertura,
    ConsultaGrandeError,
    LinhaAnomalia,
    LinhaSessao,
    SessaoRepository,
)
from app.schemas.flow import FlowResumo
from app.services.base_service import BaseSessoesService
from app.services.flow_service import FlowService
from main import app

ROTAS = [
    ("/api/flows", {"data": "2026-11-15"}),
    ("/api/flows/anomalias", {"data": "2026-11-15"}),
    ("/api/flows/anomalias/serie", {"data": "2026-11-15", "ip": "100.64.0.10"}),
]


@pytest.fixture
def repo_base():
    repo = MagicMock(spec=SessaoRepository)
    repo.cobertura.return_value = Cobertura(inicio=datetime(2026, 1, 1), fim=datetime(2026, 12, 9, 10, 5))
    repo.buscar.return_value = ([LinhaSessao(
        id=1, status="aberta", roteador="172.16.2.1", origem="100.64.0.10", ip_nat="203.0.113.10",
        bloco_inicio=25600, bloco_tamanho=512, bloco_fim=26111, protocolo="TCP",
        abertura=datetime(2026, 10, 10, 8), fechamento=None, parcial=False,
    )], 1)
    repo.resumo.return_value = FlowResumo(total=1, abertas=1)
    repo.anomalias.return_value = [LinhaAnomalia(origem="100.64.0.10", nat="203.0.113.10", roteador="172.16.2.1",
                                                 por_protocolo={"TCP": (1, 7)}, total_abertas=1, total_pico=7)]
    repo.intervalos_da_origem.return_value = [(datetime(2026, 11, 15, 1), None, "TCP")]
    return repo


@pytest.fixture
def cliente(repo_base, monkeypatch):
    """Rotas de verdade com PLOG_BUSCA_FONTE=base e o repositorio simulado."""
    monkeypatch.setattr(config, "BUSCA_FONTE", "base")
    monkeypatch.setattr(flows, "get_sessao_repository", lambda: repo_base)

    def proibido(*args, **kwargs):
        raise AssertionError("a busca na base chamou o nfdump")

    for nome in ("_connect", "fetch_raw_flows", "fetch_flows_por_chave", "_exec_nfdump"):
        monkeypatch.setattr(FlowRepository, nome, proibido)
    app.dependency_overrides[verificar_token_acesso] = lambda: object()
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


class TestFonte:
    def test_base_usa_o_servico_novo(self, monkeypatch, repo_base):
        monkeypatch.setattr(flows, "get_sessao_repository", lambda: repo_base)

        servico = flows.get_flow_service(fonte="base")

        assert isinstance(servico, BaseSessoesService) and servico.repository is repo_base

    def test_nfdump_usa_o_servico_antigo(self):
        servico = flows.get_flow_service(fonte="nfdump")

        assert isinstance(servico, FlowService) and isinstance(servico.repository, FlowRepository)

    def test_a_fonte_vem_da_configuracao(self, monkeypatch):
        monkeypatch.setattr(config, "BUSCA_FONTE", "nfdump")
        assert flows.get_fonte_busca() == "nfdump"

    def test_base_sem_url_responde_503(self, monkeypatch):
        monkeypatch.setattr(config, "SESSOES_DATABASE_URL", None)

        with pytest.raises(HTTPException) as erro:
            flows.get_sessao_repository()
        assert erro.value.status_code == 503


class TestRotasNaBase:
    def test_flows(self, cliente):
        resposta = cliente.get("/api/flows", params={"data": "2026-11-15", "ip": "203.0.113.10", "porta": 25700})

        assert resposta.status_code == 200
        corpo = resposta.json()
        assert corpo["base_atualizada_ate"] == "2026-12-09T10:05:00" and corpo["aviso"] is None
        (registro,) = corpo["registros"]
        assert (registro["status"], registro["abertura"], registro["verificado_ate"]) == (
            "aberta", "2026-10-10T08:00:00", "2026-12-09T10:05:00",
        )
        assert corpo["resumo"]["abertas"] == 1 and corpo["anomalias"]["itens"][0]["total_pico"] == 7

    def test_anomalias(self, cliente):
        resposta = cliente.get("/api/flows/anomalias", params={"data": "2026-11-15", "limiar": 5})

        assert resposta.status_code == 200
        assert [i["origem"] for i in resposta.json()["itens"]] == ["100.64.0.10"]

    def test_serie(self, cliente):
        resposta = cliente.get("/api/flows/anomalias/serie", params={"data": "2026-11-15", "ip": "100.64.0.10"})

        assert resposta.status_code == 200
        assert resposta.json()["pico"] == {"total": 1, "instante": "2026-11-15T01:00:00"}

    def test_parametro_invalido_segue_422(self, cliente):
        assert cliente.get("/api/flows", params={"data": "2026-11-15", "protocolo": "foo"}).status_code == 422


class TestErros:
    @pytest.mark.parametrize("rota,params", ROTAS)
    def test_base_fora_e_503(self, cliente, repo_base, rota, params):
        repo_base.cobertura.side_effect = BaseIndisponivelError("Base de sessoes indisponivel.")

        resposta = cliente.get(rota, params=params)

        assert (resposta.status_code, resposta.json()) == (503, {"erro": "Base de sessoes indisponivel."})

    @pytest.mark.parametrize("rota,params", ROTAS)
    def test_consulta_grande_e_504(self, cliente, repo_base, rota, params):
        for metodo in (repo_base.buscar, repo_base.anomalias, repo_base.intervalos_da_origem):
            metodo.side_effect = ConsultaGrandeError("Consulta grande demais")

        resposta = cliente.get(rota, params=params)

        assert (resposta.status_code, resposta.json()) == (504, {"erro": "Consulta grande demais"})

    @pytest.mark.parametrize("rota,params", ROTAS)
    def test_fora_da_cobertura_e_404(self, cliente, rota, params):
        resposta = cliente.get(rota, params={**params, "data": "2027-02-01"})

        assert (resposta.status_code, resposta.json()) == (404, {"erro": "Sem dados processados para o periodo."})

    @pytest.mark.parametrize("rota,params", ROTAS)
    def test_sem_token_e_401(self, repo_base, monkeypatch, rota, params):
        monkeypatch.setattr(config, "BUSCA_FONTE", "base")
        monkeypatch.setattr(flows, "get_sessao_repository", lambda: repo_base)
        app.dependency_overrides.clear()

        with TestClient(app) as client:
            resposta = client.get(rota, params=params)

        assert resposta.status_code == 401
        repo_base.buscar.assert_not_called()

    def test_sem_token_e_401_mesmo_com_a_base_sem_configurar(self, monkeypatch):
        # O login e conferido antes: quem nao entrou nao descobre o estado da base.
        monkeypatch.setattr(config, "BUSCA_FONTE", "base")
        monkeypatch.setattr(config, "SESSOES_DATABASE_URL", None)
        app.dependency_overrides.clear()

        with TestClient(app) as client:
            assert client.get("/api/flows", params={"data": "2026-11-15"}).status_code == 401

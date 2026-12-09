"""Configuracao da base de sessoes (feature base-sessoes, T1).

`app.core.config` le o ambiente na importacao; cada teste ajusta o ambiente e
recarrega o modulo. Ao final o ambiente original e restaurado e o modulo
recarregado de novo, para nao vazar estado para os outros testes.
"""

import importlib

import pytest

from app.core import config

_VARIAVEIS = (
    "PLOG_SESSOES_DATABASE_URL",
    "PLOG_BUSCA_FONTE",
    "PLOG_RETENCAO_MESES",
    "PLOG_BUSCA_TIMEOUT_S",
    "PLOG_COLETOR_MAX_ARQUIVOS",
    "PLOG_NFCAPD_INTERVALO_MIN",
    "PLOG_COLETOR_ATRASO_MAX_MIN",
    "PLOG_COLETOR_FOLGA_S",
)


@pytest.fixture
def recarregar(monkeypatch):
    """Recarrega a config com um ambiente controlado e restaura no fim."""
    monkeypatch.setenv("PLOG_SECRET_KEY", "segredo-de-teste")
    monkeypatch.setenv("PLOG_ACCESS_TOKEN_EXPIRE_MINUTES", "30")
    for nome in _VARIAVEIS:
        monkeypatch.delenv(nome, raising=False)

    def _recarregar(**ambiente):
        for nome, valor in ambiente.items():
            monkeypatch.setenv(nome, valor)
        return importlib.reload(config)

    yield _recarregar

    monkeypatch.undo()
    importlib.reload(config)


class TestPadroes:
    def test_valores_padrao(self, recarregar):
        cfg = recarregar()

        assert cfg.SESSOES_DATABASE_URL is None
        assert cfg.BUSCA_FONTE == "base"
        assert cfg.RETENCAO_MESES == 12
        assert cfg.BUSCA_TIMEOUT_S == 60
        assert cfg.COLETOR_MAX_ARQUIVOS == 2000
        assert cfg.NFCAPD_INTERVALO_MIN == 5
        assert cfg.COLETOR_ATRASO_MAX_MIN == 30
        assert cfg.COLETOR_FOLGA_S == 60

    def test_le_valores_do_ambiente(self, recarregar):
        cfg = recarregar(
            PLOG_SESSOES_DATABASE_URL="postgresql+psycopg://plog@localhost/plog",
            PLOG_BUSCA_FONTE="nfdump",
            PLOG_RETENCAO_MESES="18",
            PLOG_BUSCA_TIMEOUT_S="90",
            PLOG_COLETOR_MAX_ARQUIVOS="500",
            PLOG_NFCAPD_INTERVALO_MIN="1",
            PLOG_COLETOR_ATRASO_MAX_MIN="45",
            PLOG_COLETOR_FOLGA_S="120",
        )

        assert cfg.SESSOES_DATABASE_URL == "postgresql+psycopg://plog@localhost/plog"
        assert cfg.BUSCA_FONTE == "nfdump"
        assert cfg.RETENCAO_MESES == 18
        assert cfg.BUSCA_TIMEOUT_S == 90
        assert cfg.COLETOR_MAX_ARQUIVOS == 500
        assert cfg.NFCAPD_INTERVALO_MIN == 1
        assert cfg.COLETOR_ATRASO_MAX_MIN == 45
        assert cfg.COLETOR_FOLGA_S == 120


class TestRetencao:
    def test_doze_meses_e_aceito(self, recarregar):
        assert recarregar(PLOG_RETENCAO_MESES="12").RETENCAO_MESES == 12

    def test_menos_de_doze_meses_recusa_subir(self, recarregar):
        # BASE-15 AC4: abaixo do minimo legal (Marco Civil, art. 13) nao sobe.
        with pytest.raises(RuntimeError, match="12"):
            recarregar(PLOG_RETENCAO_MESES="11")


class TestFonteDaBusca:
    def test_fonte_invalida_recusa_subir(self, recarregar):
        with pytest.raises(RuntimeError, match="PLOG_BUSCA_FONTE"):
            recarregar(PLOG_BUSCA_FONTE="ssh")

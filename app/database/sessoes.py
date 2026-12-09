"""Banco das sessoes NAT (PostgreSQL), separado do SQLite dos usuarios.

URL em PLOG_SESSOES_DATABASE_URL; migracoes em alembic_sessoes/ (ver
alembic_sessoes.ini). Feature base-sessoes, AD-007.
"""

from pathlib import Path
from typing import Optional

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from app.core import config

_ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic_sessoes.ini"


def _url(url: Optional[str]) -> str:
    escolhida = url or config.SESSOES_DATABASE_URL
    if not escolhida:
        raise RuntimeError(
            "PLOG_SESSOES_DATABASE_URL nao definido: a base de sessoes precisa "
            "da URL do PostgreSQL."
        )
    return escolhida


def criar_engine(url: Optional[str] = None) -> Engine:
    """Engine do PostgreSQL das sessoes (pool com verificacao de conexao)."""
    return create_engine(_url(url), pool_pre_ping=True)


def migrar(url: Optional[str] = None, revisao: str = "head") -> None:
    """Aplica as migracoes ate `revisao` ("head" sobe tudo, "base" remove tudo)."""
    alembic_cfg = Config(str(_ALEMBIC_INI))
    # configparser trata % como interpolacao: escapa para senhas com %.
    alembic_cfg.set_main_option("sqlalchemy.url", _url(url).replace("%", "%%"))
    alembic_cfg.attributes["configurar_log"] = False
    if revisao == "base":
        command.downgrade(alembic_cfg, "base")
    else:
        command.upgrade(alembic_cfg, revisao)

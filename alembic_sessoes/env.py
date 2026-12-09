"""Ambiente alembic do PostgreSQL das sessoes (sem autogenerate: SQL explicito)."""

import os
import sys
from logging.config import fileConfig

from sqlalchemy import create_engine, pool

from alembic import context

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

config = context.config

# Pela linha de comando configura o log do .ini; chamado de dentro do app ou
# dos testes (migrar()), nao mexe no logging de quem chamou.
if config.config_file_name is not None and config.attributes.get("configurar_log", True):
    fileConfig(config.config_file_name)


def _url() -> str:
    url = config.get_main_option("sqlalchemy.url") or os.getenv("PLOG_SESSOES_DATABASE_URL")
    if not url:
        raise RuntimeError("PLOG_SESSOES_DATABASE_URL nao definido.")
    return url


def run_migrations_offline() -> None:
    context.configure(url=_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(_url(), poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

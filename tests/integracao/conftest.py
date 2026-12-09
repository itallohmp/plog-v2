"""Fixtures dos testes que precisam de um PostgreSQL de verdade.

Os testes daqui sao marcados `postgres` e pulam quando
PLOG_TEST_SESSOES_DATABASE_URL nao esta definido. Para rodar localmente:

    docker run -d --name plog-sessoes-teste -e POSTGRES_USER=plog         -e POSTGRES_PASSWORD=plog-teste -e POSTGRES_DB=plog_sessoes_teste         -p 127.0.0.1:55432:5432 postgres:16-alpine
    PLOG_TEST_SESSOES_DATABASE_URL=postgresql+psycopg://plog:plog-teste@127.0.0.1:55432/plog_sessoes_teste

O banco e compartilhado entre os testes (limpo com TRUNCATE antes de cada um),
entao estes testes nao rodam em paralelo.
"""

import os

import pytest
from sqlalchemy import text

from app.database.sessoes import criar_engine, migrar

URL_TESTE = os.getenv("PLOG_TEST_SESSOES_DATABASE_URL")


def pytest_collection_modifyitems(config, items):
    for item in items:
        if "tests/integracao/" in item.nodeid.replace("\\", "/"):
            item.add_marker(pytest.mark.postgres)


@pytest.fixture(scope="session")
def url_sessoes():
    if not URL_TESTE:
        pytest.skip("PLOG_TEST_SESSOES_DATABASE_URL nao definido")
    return URL_TESTE


@pytest.fixture(scope="session")
def engine_sessoes(url_sessoes):
    migrar(url_sessoes, "head")
    engine = criar_engine(url_sessoes)
    yield engine
    engine.dispose()


@pytest.fixture
def banco_sessoes(engine_sessoes):
    with engine_sessoes.begin() as conexao:
        conexao.execute(
            text("TRUNCATE sessoes, arquivos, coletor_ciclos RESTART IDENTITY CASCADE")
        )
    return engine_sessoes

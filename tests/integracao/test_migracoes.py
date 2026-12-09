"""Esquema do PostgreSQL das sessoes (feature base-sessoes, T2).

Cobre BASE-10 (modelo de dados da busca por sobreposicao) e BASE-06 (tabela de
arquivos processados): a migracao cria tudo, o downgrade remove, e as colunas
geradas `periodo`/`bloco` se comportam como a spec exige.
"""

from datetime import datetime

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DataError, IntegrityError

from app.database.sessoes import migrar

TABELAS = {"arquivos", "coletor_ciclos", "sessoes"}
INDICES = {
    "sessoes": {"sessoes_nat", "sessoes_orig", "sessoes_per", "sessoes_abert", "sessoes_fech"},
    "arquivos": {"arquivos_carimbo"},
}

T = datetime(2026, 12, 9, 11, 0, 0)


def _inserir(conexao, **campos):
    base = {
        "status": "fechada",
        "roteador": "172.16.2.1",
        "origem": "100.64.0.10",
        "ip_nat": "203.0.113.10",
        "bloco_inicio": 25600,
        "bloco_tamanho": 512,
        "bloco_fim": 26111,
        "abertura": None,
        "fechamento": None,
    }
    base.update(campos)
    return conexao.execute(
        text(
            "INSERT INTO sessoes (status, roteador, origem, ip_nat, bloco_inicio, "
            "bloco_tamanho, bloco_fim, abertura, fechamento) VALUES (:status, "
            ":roteador, :origem, :ip_nat, :bloco_inicio, :bloco_tamanho, :bloco_fim, "
            ":abertura, :fechamento) RETURNING id"
        ),
        base,
    ).scalar_one()


def _sobrepoe(conexao, sessao_id, inicio, fim):
    """A sessao casa a janela [inicio, fim)? (operador && com o intervalo da janela)."""
    return conexao.execute(
        text(
            "SELECT periodo && tsrange(:inicio, :fim, '[)') FROM sessoes WHERE id = :id"
        ),
        {"inicio": inicio, "fim": fim, "id": sessao_id},
    ).scalar_one()


class TestMigracao:
    def test_upgrade_cria_tabelas_indices_e_extensao(self, banco_sessoes):
        inspetor = inspect(banco_sessoes)

        assert TABELAS <= set(inspetor.get_table_names())
        for tabela, esperados in INDICES.items():
            nomes = {indice["name"] for indice in inspetor.get_indexes(tabela)}
            assert esperados <= nomes, tabela
        with banco_sessoes.connect() as conexao:
            extensao = conexao.execute(
                text("SELECT 1 FROM pg_extension WHERE extname = 'btree_gist'")
            ).scalar()
        assert extensao == 1

    def test_downgrade_remove_e_upgrade_recria(self, banco_sessoes, url_sessoes):
        try:
            migrar(url_sessoes, "base")
            assert TABELAS.isdisjoint(inspect(banco_sessoes).get_table_names())
        finally:
            migrar(url_sessoes, "head")
        assert TABELAS <= set(inspect(banco_sessoes).get_table_names())


class TestColunasGeradas:
    def test_periodo_da_aberta_vai_ate_o_infinito(self, banco_sessoes):
        with banco_sessoes.begin() as conexao:
            sid = _inserir(conexao, status="aberta", abertura=T)
            limites = conexao.execute(
                text(
                    "SELECT lower(periodo) = :t, upper(periodo) = 'infinity'::timestamp "
                    "FROM sessoes WHERE id = :id"
                ),
                {"t": T, "id": sid},
            ).one()
            # Aberta casa qualquer janela posterior a abertura, mesmo meses depois.
            assert _sobrepoe(conexao, sid, datetime(2027, 3, 1), datetime(2027, 3, 2))
        assert tuple(limites) == (True, True)

    def test_parcial_casa_janelas_antes_do_fechamento(self, banco_sessoes):
        with banco_sessoes.begin() as conexao:
            sid = _inserir(conexao, abertura=None, fechamento=T)
            assert _sobrepoe(conexao, sid, datetime(2026, 1, 1), datetime(2026, 1, 2))
            assert not _sobrepoe(conexao, sid, datetime(2026, 12, 9, 11, 0, 1), datetime(2026, 12, 10))

    def test_fechada_respeita_as_bordas_da_janela(self, banco_sessoes):
        # Spec, Busca AC2: casa quando abertura < fim da janela e fechamento >= inicio.
        abertura, fechamento = datetime(2026, 12, 9, 10, 0), datetime(2026, 12, 9, 12, 0)
        with banco_sessoes.begin() as conexao:
            sid = _inserir(conexao, abertura=abertura, fechamento=fechamento)
            assert _sobrepoe(conexao, sid, fechamento, datetime(2026, 12, 9, 13, 0))
            assert not _sobrepoe(conexao, sid, datetime(2026, 12, 9, 9, 0), abertura)
            assert not _sobrepoe(conexao, sid, datetime(2026, 12, 9, 12, 0, 1), datetime(2026, 12, 9, 13, 0))

    def test_sessao_de_zero_segundos_nao_some(self, banco_sessoes):
        with banco_sessoes.begin() as conexao:
            sid = _inserir(conexao, abertura=T, fechamento=T)
            assert _sobrepoe(conexao, sid, datetime(2026, 12, 9, 10, 59), datetime(2026, 12, 9, 11, 1))
            assert _sobrepoe(conexao, sid, T, datetime(2026, 12, 9, 11, 1))

    def test_bloco_contem_as_portas_das_pontas(self, banco_sessoes):
        with banco_sessoes.begin() as conexao:
            sid = _inserir(conexao, abertura=T)
            contem = lambda porta: conexao.execute(  # noqa: E731
                text("SELECT bloco @> CAST(:porta AS integer) FROM sessoes WHERE id = :id"),
                {"porta": porta, "id": sid},
            ).scalar_one()
            assert contem(25600) and contem(26111)
            assert not contem(25599) and not contem(26112)

    def test_bloco_sem_fim_vira_a_porta_inicial(self, banco_sessoes):
        with banco_sessoes.begin() as conexao:
            sid = _inserir(conexao, abertura=T, bloco_tamanho=None, bloco_fim=None)
            contem = lambda porta: conexao.execute(  # noqa: E731
                text("SELECT bloco @> CAST(:porta AS integer) FROM sessoes WHERE id = :id"),
                {"porta": porta, "id": sid},
            ).scalar_one()
            assert contem(25600)
            assert not contem(25601)


class TestRestricoes:
    def test_abertura_depois_do_fechamento_e_recusada(self, banco_sessoes):
        # O PostgreSQL calcula a coluna gerada `periodo` antes do CHECK, entao a
        # recusa chega como DataError (intervalo invertido); o CHECK fica como
        # segunda barreira. O que a spec exige: a linha nao entra.
        with pytest.raises((DataError, IntegrityError)):
            with banco_sessoes.begin() as conexao:
                _inserir(conexao, abertura=datetime(2026, 12, 9, 12, 0), fechamento=T)
        with banco_sessoes.connect() as conexao:
            assert conexao.execute(text("SELECT count(*) FROM sessoes")).scalar_one() == 0

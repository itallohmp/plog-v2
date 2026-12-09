"""base de sessoes NAT: arquivos, ciclos do coletor e sessoes

Revision ID: 0001_base_sessoes
Revises:
Create Date: 2026-12-09

Ver .specs/features/base-sessoes/design.md (Data Models).
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0001_base_sessoes"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # GiST com inet/int junto de range. Exige superusuario na primeira vez.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

    op.execute(
        """
        CREATE TABLE arquivos (
            id            serial PRIMARY KEY,
            caminho       text NOT NULL UNIQUE,
            carimbo       timestamp NOT NULL,
            status        text NOT NULL CHECK (status IN ('processado', 'erro', 'falhou')),
            tentativas    smallint NOT NULL DEFAULT 0,
            erro          text,
            eventos       integer,
            creates       integer,
            deletes       integer,
            parciais      integer,
            indefinidos   integer,
            duracao_ms    integer,
            atualizado_em timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX arquivos_carimbo ON arquivos (carimbo) WHERE status = 'processado'"
    )

    op.execute(
        """
        CREATE TABLE coletor_ciclos (
            id          serial PRIMARY KEY,
            inicio      timestamptz NOT NULL,
            fim         timestamptz,
            processados integer NOT NULL DEFAULT 0,
            pendentes   integer,
            erro        text
        )
        """
    )

    # periodo fechado nos dois lados ('[]'): com '[)' uma sessao de 0 s seria um
    # intervalo vazio e nunca casaria uma janela. Assim [a, f] casa a janela
    # [i, e) exatamente quando a < e e f >= i (spec, Busca AC2).
    op.execute(
        """
        CREATE TABLE sessoes (
            id                 bigserial PRIMARY KEY,
            status             text NOT NULL CHECK (status IN ('aberta', 'fechada', 'indefinida')),
            roteador           inet,
            origem             inet,
            ip_nat             inet,
            bloco_inicio       integer,
            bloco_tamanho      integer,
            bloco_fim          integer,
            protocolo          text NOT NULL DEFAULT '',
            abertura           timestamp,
            fechamento         timestamp,
            parcial            boolean NOT NULL DEFAULT false,
            arquivo_abertura   integer REFERENCES arquivos (id),
            arquivo_fechamento integer REFERENCES arquivos (id),
            periodo tsrange GENERATED ALWAYS AS (
                tsrange(coalesce(abertura, '-infinity'::timestamp),
                        coalesce(fechamento, 'infinity'::timestamp), '[]')
            ) STORED,
            bloco int4range GENERATED ALWAYS AS (
                int4range(bloco_inicio, coalesce(bloco_fim, bloco_inicio), '[]')
            ) STORED,
            CHECK (fechamento IS NULL OR abertura IS NULL OR abertura <= fechamento)
        )
        """
    )
    # Oficio: IP publico + porta + instante.
    op.execute("CREATE INDEX sessoes_nat ON sessoes USING gist (ip_nat, bloco, periodo)")
    # Busca pelo assinante (IP interno).
    op.execute("CREATE INDEX sessoes_orig ON sessoes USING gist (origem, periodo)")
    # Janela sem IP (e filtro por roteador, que tem poucos valores).
    op.execute("CREATE INDEX sessoes_per ON sessoes USING gist (periodo)")
    # Pareamento do coletor: so as abertas.
    op.execute(
        "CREATE INDEX sessoes_abert ON sessoes "
        "(roteador, origem, ip_nat, bloco_inicio, bloco_tamanho, abertura) "
        "WHERE status = 'aberta'"
    )
    # Retencao.
    op.execute(
        "CREATE INDEX sessoes_fech ON sessoes (fechamento) WHERE fechamento IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS sessoes")
    op.execute("DROP TABLE IF EXISTS coletor_ciclos")
    op.execute("DROP TABLE IF EXISTS arquivos")
    # A extensao btree_gist fica: pode servir a outros bancos/objetos e
    # remove-la exige superusuario.

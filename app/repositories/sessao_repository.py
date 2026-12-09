"""Unico lugar que fala com o PostgreSQL das sessoes (feature base-sessoes).

Parte do coletor: trava exclusiva, arquivos pendentes, leitura das abertas e
parciais das chaves de um arquivo e gravacao do plano do pareamento. A busca
(T10/T11) acrescenta os metodos de leitura.

Transacao: o ciclo abre uma por arquivo com `transacao()` e passa a conexao
para `abertas_por_chaves`, `parciais_recentes` e `aplicar`; tudo daquele
arquivo entra ou nada entra. `registrar_tentativa` usa transacao propria, para
sobreviver ao rollback do arquivo que falhou.
"""

from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
from typing import Dict, Iterable, Iterator, List, Optional

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from app.coletor.fonte import ArquivoNfcapd
from app.coletor.pareamento import ChaveSessao, Plano, SessaoAberta, SessaoParcial

# Chave fixa do pg_try_advisory_lock do coletor ("PLOGCOL" em ASCII, cabe em bigint).
TRAVA_COLETOR = 0x504C4F47434F4C

MAX_TENTATIVAS = 3

# Chaves passadas como cinco arrays paralelos e desfeitas com unnest. Roteador
# e tamanho do bloco podem ser NULL na chave: IS NOT DISTINCT FROM, nao "=".
_JUNCAO_CHAVES = """
    JOIN unnest(CAST(:roteadores AS inet[]), CAST(:origens AS inet[]), CAST(:nats AS inet[]),
                CAST(:inicios AS integer[]), CAST(:tamanhos AS integer[]))
         AS k(roteador, origem, ip_nat, bloco_inicio, bloco_tamanho)
      ON s.roteador IS NOT DISTINCT FROM k.roteador
     AND s.origem = k.origem
     AND s.ip_nat = k.ip_nat
     AND s.bloco_inicio = k.bloco_inicio
     AND s.bloco_tamanho IS NOT DISTINCT FROM k.bloco_tamanho
"""


def _parametros_chaves(chaves: Iterable[ChaveSessao]) -> Dict[str, list]:
    unicas = list(dict.fromkeys(chaves))
    return {
        "roteadores": [c[0] for c in unicas],
        "origens": [c[1] for c in unicas],
        "nats": [c[2] for c in unicas],
        "inicios": [c[3] for c in unicas],
        "tamanhos": [c[4] for c in unicas],
    }


def _chave_da_linha(linha) -> ChaveSessao:
    # psycopg devolve inet como objeto ipaddress; a chave do pareamento e texto.
    roteador = str(linha.roteador) if linha.roteador is not None else None
    return (roteador, str(linha.origem), str(linha.ip_nat), linha.bloco_inicio, linha.bloco_tamanho)


class SessaoRepository:
    def __init__(self, engine: Engine):
        self.engine = engine

    # ------------------------------------------------------------------ trava

    @contextmanager
    def trava_coletor(self) -> Iterator[bool]:
        """True se esta execucao pegou a trava; False se outro coletor ja roda.

        Trava de sessao do PostgreSQL, numa conexao propria mantida aberta ate o
        fim do bloco; cai sozinha se o processo morrer.
        """
        conexao = self.engine.connect()
        pegou = False
        try:
            pegou = bool(conexao.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": TRAVA_COLETOR}).scalar())
            conexao.commit()
            yield pegou
        finally:
            try:
                if pegou:
                    conexao.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": TRAVA_COLETOR})
                    conexao.commit()
            finally:
                conexao.close()

    # --------------------------------------------------------------- arquivos

    @contextmanager
    def transacao(self) -> Iterator[Connection]:
        with self.engine.begin() as conexao:
            yield conexao

    def pendentes(self, arquivos: List[ArquivoNfcapd]) -> List[ArquivoNfcapd]:
        """Arquivos ainda por processar: tira os `processado` e os `falhou`."""
        if not arquivos:
            return []
        with self.engine.connect() as conexao:
            resolvidos = set(
                conexao.execute(
                    text("SELECT caminho FROM arquivos WHERE status IN ('processado', 'falhou') AND caminho = ANY(:caminhos)"),
                    {"caminhos": [a.caminho for a in arquivos]},
                ).scalars()
            )
        return [a for a in arquivos if a.caminho not in resolvidos]

    def ultimo_carimbo(self) -> Optional[datetime]:
        with self.engine.connect() as conexao:
            return conexao.execute(text("SELECT max(carimbo) FROM arquivos WHERE status = 'processado'")).scalar()

    def registrar_tentativa(self, arquivo: ArquivoNfcapd, erro: str) -> str:
        """Conta uma tentativa falha do arquivo; devolve 'erro' ou, na 3a, 'falhou'."""
        with self.engine.begin() as conexao:
            return conexao.execute(
                text(
                    """
                    INSERT INTO arquivos (caminho, carimbo, status, tentativas, erro)
                    VALUES (:caminho, :carimbo, 'erro', 1, :erro)
                    ON CONFLICT (caminho) DO UPDATE SET
                        tentativas = arquivos.tentativas + 1,
                        status = CASE WHEN arquivos.tentativas + 1 >= :maximo THEN 'falhou' ELSE 'erro' END,
                        erro = EXCLUDED.erro,
                        atualizado_em = now()
                    RETURNING status
                    """
                ),
                {"caminho": arquivo.caminho, "carimbo": arquivo.carimbo, "erro": erro[:2000], "maximo": MAX_TENTATIVAS},
            ).scalar_one()

    # ---------------------------------------------- leitura para o pareamento

    def abertas_por_chaves(self, conexao: Connection, chaves: Iterable[ChaveSessao]) -> Dict[ChaveSessao, List[SessaoAberta]]:
        """Sessoes abertas das chaves pedidas, travadas ate o fim da transacao."""
        parametros = _parametros_chaves(chaves)
        if not parametros["origens"]:
            return {}
        linhas = conexao.execute(
            text(
                "SELECT s.id, s.roteador, s.origem, s.ip_nat, s.bloco_inicio, s.bloco_tamanho, "
                "s.abertura, s.protocolo FROM sessoes s" + _JUNCAO_CHAVES
                + " WHERE s.status = 'aberta' FOR UPDATE OF s"
            ),
            parametros,
        )
        resultado: Dict[ChaveSessao, List[SessaoAberta]] = defaultdict(list)
        for linha in linhas:
            resultado[_chave_da_linha(linha)].append(
                SessaoAberta(id=linha.id, abertura=linha.abertura, protocolo=linha.protocolo)
            )
        return dict(resultado)

    def parciais_recentes(
        self, conexao: Connection, chaves: Iterable[ChaveSessao], desde: datetime
    ) -> Dict[ChaveSessao, List[SessaoParcial]]:
        """Parciais das chaves pedidas com fechamento >= desde (parcial vizinha)."""
        parametros = _parametros_chaves(chaves)
        if not parametros["origens"]:
            return {}
        parametros["desde"] = desde
        linhas = conexao.execute(
            text(
                "SELECT s.id, s.roteador, s.origem, s.ip_nat, s.bloco_inicio, s.bloco_tamanho, "
                "s.fechamento, s.protocolo FROM sessoes s" + _JUNCAO_CHAVES
                + " WHERE s.parcial AND s.abertura IS NULL AND s.fechamento >= :desde FOR UPDATE OF s"
            ),
            parametros,
        )
        resultado: Dict[ChaveSessao, List[SessaoParcial]] = defaultdict(list)
        for linha in linhas:
            resultado[_chave_da_linha(linha)].append(
                SessaoParcial(id=linha.id, fechamento=linha.fechamento, protocolo=linha.protocolo)
            )
        return dict(resultado)

    # ---------------------------------------------------------------- gravacao

    def aplicar(self, conexao: Connection, arquivo: ArquivoNfcapd, plano: Plano, duracao_ms: int) -> int:
        """Grava o plano e registra o arquivo como processado, na transacao dada.

        Devolve o id do arquivo. Fechamentos e completar so tocam linhas no
        estado esperado (aberta / parcial): se outra coisa mudou a linha, nada
        e sobrescrito.
        """
        contagem = plano.contagem
        arquivo_id = conexao.execute(
            text(
                """
                INSERT INTO arquivos (caminho, carimbo, status, tentativas, eventos, creates,
                                      deletes, parciais, indefinidos, duracao_ms)
                VALUES (:caminho, :carimbo, 'processado', 0, :eventos, :creates,
                        :deletes, :parciais, :indefinidos, :duracao_ms)
                ON CONFLICT (caminho) DO UPDATE SET
                    status = 'processado', erro = NULL, eventos = EXCLUDED.eventos,
                    creates = EXCLUDED.creates, deletes = EXCLUDED.deletes,
                    parciais = EXCLUDED.parciais, indefinidos = EXCLUDED.indefinidos,
                    duracao_ms = EXCLUDED.duracao_ms, atualizado_em = now()
                RETURNING id
                """
            ),
            {
                "caminho": arquivo.caminho,
                "carimbo": arquivo.carimbo,
                "eventos": contagem.eventos,
                "creates": contagem.creates,
                "deletes": contagem.deletes,
                "parciais": contagem.parciais,
                "indefinidos": contagem.indefinidos,
                "duracao_ms": duracao_ms,
            },
        ).scalar_one()

        if plano.novas:
            conexao.execute(
                text(
                    """
                    INSERT INTO sessoes (status, roteador, origem, ip_nat, bloco_inicio, bloco_tamanho,
                                         bloco_fim, protocolo, abertura, fechamento, parcial,
                                         arquivo_abertura, arquivo_fechamento)
                    VALUES (:status, :roteador, :origem, :ip_nat, :bloco_inicio, :bloco_tamanho,
                            :bloco_fim, :protocolo, :abertura, :fechamento, :parcial,
                            :arquivo_abertura, :arquivo_fechamento)
                    """
                ),
                [
                    {
                        "status": n.status,
                        "roteador": n.roteador,
                        "origem": n.origem,
                        "ip_nat": n.ip_nat,
                        "bloco_inicio": n.bloco_inicio,
                        "bloco_tamanho": n.bloco_tamanho,
                        "bloco_fim": n.bloco_fim,
                        "protocolo": n.protocolo,
                        "abertura": n.abertura,
                        "fechamento": n.fechamento,
                        "parcial": n.parcial,
                        "arquivo_abertura": arquivo_id if n.abertura is not None else None,
                        "arquivo_fechamento": arquivo_id if n.fechamento is not None else None,
                    }
                    for n in sorted(plano.novas, key=lambda n: n.ordem)
                ],
            )

        if plano.fechamentos:
            conexao.execute(
                text(
                    "UPDATE sessoes SET status = 'fechada', fechamento = :fechamento, protocolo = :protocolo, "
                    "arquivo_fechamento = :arquivo WHERE id = :id AND status = 'aberta'"
                ),
                [{"id": f.id, "fechamento": f.fechamento, "protocolo": f.protocolo, "arquivo": arquivo_id} for f in plano.fechamentos],
            )

        if plano.completar:
            conexao.execute(
                text(
                    "UPDATE sessoes SET abertura = :abertura, parcial = false, protocolo = :protocolo, "
                    "arquivo_abertura = :arquivo WHERE id = :id AND parcial AND abertura IS NULL"
                ),
                [{"id": c.id, "abertura": c.abertura, "protocolo": c.protocolo, "arquivo": arquivo_id} for c in plano.completar],
            )

        return arquivo_id

    # ------------------------------------------------------------------ ciclos

    def iniciar_ciclo(self) -> int:
        with self.engine.begin() as conexao:
            return conexao.execute(text("INSERT INTO coletor_ciclos (inicio) VALUES (now()) RETURNING id")).scalar_one()

    def encerrar_ciclo(self, ciclo_id: int, processados: int, pendentes: int, erro: Optional[str] = None) -> None:
        with self.engine.begin() as conexao:
            conexao.execute(
                text("UPDATE coletor_ciclos SET fim = now(), processados = :p, pendentes = :r, erro = :e WHERE id = :id"),
                {"id": ciclo_id, "p": processados, "r": pendentes, "e": erro[:2000] if erro else None},
            )

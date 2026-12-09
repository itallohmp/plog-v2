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
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

import psycopg
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError, OperationalError

from app.core import config
from app.parsers.nat_session import formatar_duracao
from app.schemas.flow import FlowResumo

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


class BaseIndisponivelError(RuntimeError):
    """O PostgreSQL das sessoes nao respondeu (a API devolve 503)."""


class ConsultaGrandeError(RuntimeError):
    """A consulta passou de PLOG_BUSCA_TIMEOUT_S (a API devolve 504)."""


@dataclass(frozen=True)
class Cobertura:
    """Periodo que a base cobre: do carimbo mais antigo ao fim do mais recente."""

    inicio: datetime
    fim: datetime  # base_atualizada_ate = ultimo carimbo + intervalo do nfcapd


@dataclass
class FiltroBase:
    """Filtros da busca, ja traduzidos para o banco."""

    trechos: List[Tuple[datetime, datetime]]  # [inicio, fim), ver app/services/janela.py
    ip: Optional[str] = None
    porta: Optional[int] = None
    protocolos: Optional[List[str]] = None  # nomes como gravados: TCP, UDP, ICMP
    estados: Optional[List[str]] = None


@dataclass
class LinhaSessao:
    id: int
    status: str
    roteador: Optional[str]
    origem: Optional[str]
    ip_nat: Optional[str]
    bloco_inicio: Optional[int]
    bloco_tamanho: Optional[int]
    bloco_fim: Optional[int]
    protocolo: str
    abertura: Optional[datetime]
    fechamento: Optional[datetime]
    parcial: bool


@dataclass
class LinhaAnomalia:
    """Blocos de uma origem na janela: por protocolo (abertas, pico) e no total."""

    origem: str
    nat: Optional[str]
    roteador: Optional[str]
    por_protocolo: Dict[str, Tuple[int, int]] = field(default_factory=dict)
    total_abertas: int = 0
    total_pico: int = 0


_COLUNAS_SESSAO = (
    "id, status, host(roteador) AS roteador, host(origem) AS origem, host(ip_nat) AS ip_nat, "
    "bloco_inicio, bloco_tamanho, bloco_fim, protocolo, abertura, fechamento, parcial"
)


def _trechos_sql(filtro: FiltroBase) -> str:
    """Os trechos como tabela t(i, e); usa os mesmos parametros :iN/:eN do _onde."""
    linhas = ", ".join(
        f"(CAST(:i{n} AS timestamp), CAST(:e{n} AS timestamp))" for n in range(len(filtro.trechos))
    )
    return f"(VALUES {linhas}) AS t(i, e)"


# Cada sessao (nao indefinida, com abertura) recortada a cada trecho que toca:
# [greatest(abertura, i), least(fim, e)]. A aberta termina no fim do trecho.
_FIM_RECORTADO = "least(coalesce(s.fechamento, t.e), t.e)"
_RECORTES = """
    recortes AS (
        SELECT s.origem, s.protocolo,
               greatest(s.abertura, t.i) AS ini,
               {fim} AS fim
          FROM base s JOIN {trechos}
            ON s.abertura < t.e AND coalesce(s.fechamento, 'infinity') >= t.i
         WHERE s.abertura IS NOT NULL
    )"""


def _onde(filtro: FiltroBase) -> Tuple[str, Dict[str, Any]]:
    """WHERE da busca. A estrutura e fixa; os valores vao sempre como parametro.

    - janela: `periodo && tsrange(inicio, fim, '[)')` por trecho, unidos por OR
      (cada um usa o indice GiST). Com periodo '[]', a sessao [a, f] casa o
      trecho [i, e) quando a < e e f >= i (spec, Busca AC2);
    - indefinida sem horario fica fora (periodo seria (-inf, inf));
    - porta: `bloco_inicio IS NOT NULL`, porque int4range(NULL, NULL) contem
      qualquer porta.
    """
    parametros: Dict[str, Any] = {}
    janela = []
    for n, (inicio, fim) in enumerate(filtro.trechos):
        janela.append(f"periodo && tsrange(:i{n}, :e{n}, '[)')")
        parametros[f"i{n}"] = inicio
        parametros[f"e{n}"] = fim
    condicoes = ["(" + " OR ".join(janela) + ")", "NOT (status = 'indefinida' AND abertura IS NULL)"]
    if filtro.ip:
        condicoes.append("(origem = CAST(:ip AS inet) OR ip_nat = CAST(:ip AS inet) OR roteador = CAST(:ip AS inet))")
        parametros["ip"] = filtro.ip
    if filtro.porta is not None:
        condicoes.append("(bloco_inicio IS NOT NULL AND bloco @> CAST(:porta AS integer))")
        parametros["porta"] = filtro.porta
    if filtro.protocolos:
        condicoes.append("protocolo = ANY(:protocolos)")
        parametros["protocolos"] = list(filtro.protocolos)
    if filtro.estados:
        condicoes.append("status = ANY(:estados)")
        parametros["estados"] = list(filtro.estados)
    return " AND ".join(condicoes), parametros


class SessaoRepository:
    def __init__(self, engine: Engine, timeout_s: Optional[float] = None):
        self.engine = engine
        self.timeout_s = timeout_s if timeout_s is not None else config.BUSCA_TIMEOUT_S

    # ------------------------------------------------------------------ busca

    @contextmanager
    def _leitura(self) -> Iterator[Connection]:
        """Transacao de leitura com statement_timeout; traduz as falhas do banco."""
        try:
            with self.engine.begin() as conexao:
                conexao.execute(
                    text("SELECT set_config('statement_timeout', :ms, true)"),
                    {"ms": str(int(self.timeout_s * 1000))},
                )
                yield conexao
        except DBAPIError as exc:
            if isinstance(exc.orig, psycopg.errors.QueryCanceled):
                raise ConsultaGrandeError(
                    "Consulta grande demais: restrinja o periodo ou informe um IP."
                ) from exc
            if isinstance(exc, OperationalError) or exc.connection_invalidated:
                raise BaseIndisponivelError("Base de sessoes indisponivel.") from exc
            raise

    def cobertura(self) -> Optional[Cobertura]:
        with self._leitura() as conexao:
            inicio, ultimo = conexao.execute(
                text("SELECT min(carimbo), max(carimbo) FROM arquivos WHERE status = 'processado'")
            ).one()
        if inicio is None:
            return None
        return Cobertura(inicio=inicio, fim=ultimo + timedelta(minutes=config.NFCAPD_INTERVALO_MIN))

    def buscar(self, filtro: FiltroBase, offset: int, limite: int) -> Tuple[List[LinhaSessao], int]:
        """Pagina das sessoes que casam, pelo inicio conhecido, e o total."""
        onde, parametros = _onde(filtro)
        with self._leitura() as conexao:
            total = conexao.execute(text(f"SELECT count(*) FROM sessoes WHERE {onde}"), parametros).scalar_one()
            linhas = conexao.execute(
                text(
                    f"SELECT {_COLUNAS_SESSAO} FROM sessoes WHERE {onde} "
                    "ORDER BY coalesce(abertura, fechamento), id LIMIT :limite OFFSET :offset"
                ),
                {**parametros, "limite": limite, "offset": offset},
            ).all()
        return [LinhaSessao(**linha._mapping) for linha in linhas], total

    def resumo(self, filtro: FiltroBase) -> FlowResumo:
        """Mesmo agregado do FlowService._resumir, calculado no banco."""
        onde, parametros = _onde(filtro)
        with self._leitura() as conexao:
            linha = conexao.execute(
                text(
                    f"""
                    SELECT count(*) AS total,
                           count(*) FILTER (WHERE status = 'aberta') AS abertas,
                           count(*) FILTER (WHERE status = 'fechada') AS fechadas,
                           count(*) FILTER (WHERE status = 'indefinida') AS indefinidas,
                           count(*) FILTER (WHERE parcial) AS parciais,
                           avg(extract(epoch FROM fechamento - abertura)) FILTER (
                               WHERE status <> 'indefinida' AND abertura IS NOT NULL AND fechamento IS NOT NULL
                           ) AS media
                      FROM sessoes WHERE {onde}
                    """
                ),
                parametros,
            ).one()
            por_protocolo = dict(
                conexao.execute(
                    text(f"SELECT protocolo, count(*) FROM sessoes WHERE {onde} GROUP BY protocolo"), parametros
                ).all()
            )
        media = float(linha.media) if linha.media is not None else None
        return FlowResumo(
            total=linha.total,
            abertas=linha.abertas,
            fechadas=linha.fechadas,
            indefinidas=linha.indefinidas,
            parciais=linha.parciais,
            duracao_media_segundos=media,
            duracao_media=formatar_duracao(media),
            por_protocolo=por_protocolo,
        )

    def anomalias(self, filtro: FiltroBase, piso: int) -> List[LinhaAnomalia]:
        """Blocos por origem na janela, para o ranking (AD-006), calculados no banco.

        Mesma varredura do concorrencia.pico: +1 na abertura e -1 no fechamento
        de cada recorte, fechamento antes de abertura no mesmo instante, e o pico
        e o maior valor da soma acumulada (por origem x protocolo e por origem).
        O recorte a janela e intencional (design, "Anomalias em SQL"): uma sessao
        aberta meses antes so conta dentro do periodo consultado. Indefinidas nao
        sao bloco; parciais nao tem abertura e ficam fora do pico. Volta so as
        origens com pico ou abertas >= piso, da mais critica a menos.
        """
        onde, parametros = _onde(filtro)
        sql = f"""
            WITH base AS (
                SELECT id, host(origem) AS origem, host(ip_nat) AS nat, host(roteador) AS roteador,
                       protocolo, status, abertura, fechamento
                  FROM sessoes
                 WHERE {onde} AND status <> 'indefinida' AND origem IS NOT NULL
            ),
            {_RECORTES.format(trechos=_trechos_sql(filtro), fim=_FIM_RECORTADO)},
            bordas AS (
                SELECT origem, protocolo, ini AS instante, 1 AS delta FROM recortes
                UNION ALL
                SELECT origem, protocolo, fim, -1 FROM recortes
            ),
            acumulado AS (
                SELECT origem, protocolo,
                       sum(delta) OVER (PARTITION BY origem, protocolo ORDER BY instante, delta
                                        ROWS UNBOUNDED PRECEDING) AS no_protocolo,
                       sum(delta) OVER (PARTITION BY origem ORDER BY instante, delta
                                        ROWS UNBOUNDED PRECEDING) AS na_origem
                  FROM bordas
            ),
            pico_protocolo AS (
                SELECT origem, protocolo, max(no_protocolo) AS pico FROM acumulado GROUP BY origem, protocolo
            ),
            pico_origem AS (
                SELECT origem, max(na_origem) AS pico FROM acumulado GROUP BY origem
            ),
            por_protocolo AS (
                SELECT b.origem, b.protocolo,
                       count(*) FILTER (WHERE b.status = 'aberta') AS abertas,
                       coalesce(max(pp.pico), 0) AS pico
                  FROM base b LEFT JOIN pico_protocolo pp USING (origem, protocolo)
                 GROUP BY b.origem, b.protocolo
            ),
            identidade AS (
                SELECT DISTINCT ON (origem) origem, nat, roteador
                  FROM base ORDER BY origem, coalesce(abertura, fechamento), id
            )
            SELECT i.origem, i.nat, i.roteador,
                   json_object_agg(pp.protocolo, json_build_array(pp.abertas, pp.pico)) AS por_protocolo,
                   sum(pp.abertas)::int AS total_abertas,
                   coalesce(max(po.pico), 0)::int AS total_pico
              FROM identidade i
              JOIN por_protocolo pp USING (origem)
              LEFT JOIN pico_origem po USING (origem)
             GROUP BY i.origem, i.nat, i.roteador
            HAVING coalesce(max(po.pico), 0) >= :piso OR sum(pp.abertas) >= :piso
             ORDER BY total_pico DESC, total_abertas DESC, i.origem
        """
        with self._leitura() as conexao:
            linhas = conexao.execute(text(sql), {**parametros, "piso": piso}).all()
        return [
            LinhaAnomalia(
                origem=linha.origem,
                nat=linha.nat,
                roteador=linha.roteador,
                por_protocolo={proto: (int(a), int(p)) for proto, (a, p) in linha.por_protocolo.items()},
                total_abertas=linha.total_abertas,
                total_pico=linha.total_pico,
            )
            for linha in linhas
        ]

    def intervalos_da_origem(
        self, filtro: FiltroBase, origem: str
    ) -> List[Tuple[datetime, Optional[datetime], str]]:
        """Recortes dos blocos de `origem` na janela, para a serie do modal.

        Os mesmos recortes das anomalias, entao o maximo da curva bate com o pico
        do ranking. O recorte do ultimo trecho que segue ativo depois do fim fica
        sem fechamento (a curva nao cai a zero so porque a janela acabou).
        """
        filtro_origem = FiltroBase(trechos=filtro.trechos)
        onde, parametros = _onde(filtro_origem)
        # Segue ativo depois do ultimo trecho: sem fechamento.
        fim = (
            f"CASE WHEN t.e = :e{len(filtro.trechos) - 1} AND coalesce(s.fechamento, 'infinity') > t.e "
            f"THEN NULL ELSE {_FIM_RECORTADO} END"
        )
        sql = f"""
            WITH base AS (
                SELECT host(origem) AS origem, protocolo, abertura, fechamento
                  FROM sessoes
                 WHERE {onde} AND status <> 'indefinida' AND origem = CAST(:origem AS inet)
            ),
            {_RECORTES.format(trechos=_trechos_sql(filtro_origem), fim=fim)}
            SELECT ini, fim, protocolo FROM recortes ORDER BY ini, fim NULLS LAST
        """
        with self._leitura() as conexao:
            linhas = conexao.execute(text(sql), {**parametros, "origem": origem}).all()
        return [(linha.ini, linha.fim, linha.protocolo) for linha in linhas]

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

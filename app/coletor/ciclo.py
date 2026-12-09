"""Um ciclo do coletor: lista, le, pareia e grava os arquivos pendentes.

Fluxo (design base-sessoes, CLI do coletor):
trava -> listar(desde o dia do ultimo carimbo, ou tudo) -> pendentes -> para
cada arquivo, em ordem: ler, buscar parciais e abertas das chaves, planejar,
aplicar e COMMIT (uma transacao por arquivo).

Parada no primeiro problema, porque a ordem importa (um delete so fecha a
sessao certa se os arquivos anteriores ja entraram):
- arquivo ilegivel: conta tentativa e encerra; na 3a ele vira `falhou` e o
  ciclo seguinte passa adiante;
- fonte fora do ar ou banco fora: encerra sem contar tentativa.
"""

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as hora
from typing import Optional

from sqlalchemy.exc import SQLAlchemyError

from app.coletor.fonte import ArquivoIlegivelError, FonteIndisponivelError
from app.coletor.pareamento import chaves_do_arquivo, planejar
from app.core import config
from app.repositories.sessao_repository import SessaoRepository

log = logging.getLogger("plog.coletor")


@dataclass
class ResultadoCiclo:
    travado: bool = False  # outro coletor estava rodando; nada foi feito
    processados: int = 0
    pendentes: int = 0  # arquivos que continuam por processar depois do ciclo
    falha: Optional[str] = None


def coletar(fonte, repo: SessaoRepository, max_arquivos: Optional[int] = None, folga: Optional[timedelta] = None) -> ResultadoCiclo:
    """Roda um ciclo. Nunca levanta por fonte ou banco fora: devolve `falha`."""
    limite = max_arquivos or config.COLETOR_MAX_ARQUIVOS
    folga = folga if folga is not None else timedelta(seconds=config.COLETOR_FOLGA_S)

    with repo.trava_coletor() as pegou:
        if not pegou:
            log.info("outro coletor em execucao; nada a fazer")
            return ResultadoCiclo(travado=True)

        resultado = ResultadoCiclo()
        ciclo_id = repo.iniciar_ciclo()
        try:
            _processar(fonte, repo, limite, folga, resultado)
        except SQLAlchemyError as exc:
            resultado.falha = f"banco de sessoes: {exc.__class__.__name__}: {exc}"
            log.error("ciclo interrompido: %s", resultado.falha)
        finally:
            try:
                repo.encerrar_ciclo(ciclo_id, resultado.processados, resultado.pendentes, resultado.falha)
            except SQLAlchemyError:
                log.exception("nao foi possivel registrar o fim do ciclo")
        log.info(
            "ciclo: processados=%d pendentes=%d falha=%s",
            resultado.processados, resultado.pendentes, resultado.falha or "-",
        )
        return resultado


def _processar(fonte, repo: SessaoRepository, limite: int, folga: timedelta, resultado: ResultadoCiclo) -> None:
    ultimo = repo.ultimo_carimbo()
    desde = datetime.combine(ultimo.date(), hora()) if ultimo else None
    try:
        arquivos = repo.pendentes(fonte.listar(desde))
    except FonteIndisponivelError as exc:
        resultado.falha = str(exc)
        log.warning("fonte indisponivel: %s", exc)
        return

    resultado.pendentes = len(arquivos)
    for arquivo in arquivos[:limite]:
        inicio = time.monotonic()
        try:
            eventos = fonte.ler(arquivo)
        except ArquivoIlegivelError as exc:
            estado = repo.registrar_tentativa(arquivo, str(exc))
            resultado.falha = f"{arquivo.caminho}: {exc}"
            log.warning("arquivo ilegivel (%s): %s", estado, resultado.falha)
            return
        except FonteIndisponivelError as exc:
            resultado.falha = str(exc)
            log.warning("fonte indisponivel: %s", exc)
            return

        chaves = chaves_do_arquivo(eventos)
        with repo.transacao() as conexao:
            parciais = {}
            if chaves.de_creates:
                parciais = repo.parciais_recentes(conexao, chaves.de_creates, chaves.primeiro_create)
            # As abertas das chaves com parcial tambem vem: com uma aberta no
            # intervalo, a parcial vizinha nao e completada (pode ser dela).
            abertas = repo.abertas_por_chaves(conexao, chaves.de_deletes | set(parciais))
            plano = planejar(eventos, abertas, parciais, folga)
            duracao_ms = int((time.monotonic() - inicio) * 1000)
            repo.aplicar(conexao, arquivo, plano, duracao_ms)

        resultado.processados += 1
        resultado.pendentes -= 1
        c = plano.contagem
        log.info(
            "arquivo=%s eventos=%d creates=%d deletes=%d parciais=%d indefinidos=%d duracao_ms=%d",
            arquivo.caminho, c.eventos, c.creates, c.deletes, c.parciais, c.indefinidos, duracao_ms,
        )

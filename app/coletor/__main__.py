"""Linha de comando do coletor: `python -m app.coletor coletar [--max-arquivos N]`.

Chamado pelo timer do systemd a cada 2 min. Sai 0 quando o ciclo terminou
(mesmo sem trabalho, ou com outro coletor rodando) e 1 quando parou por falha
(fonte, arquivo ou banco), para o systemd registrar.
"""

import argparse
import logging
import sys
from typing import List, Optional

from app.coletor.ciclo import coletar
from app.coletor.fonte import FonteLocal, FonteSSH
from app.core import config
from app.database.sessoes import criar_engine
from app.repositories.sessao_repository import SessaoRepository


def _positivo(valor: str) -> int:
    numero = int(valor)
    if numero < 1:
        raise argparse.ArgumentTypeError("precisa ser 1 ou mais")
    return numero


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.coletor", description="Coletor da base de sessoes NAT")
    comandos = parser.add_subparsers(dest="comando", required=True)
    coleta = comandos.add_parser("coletar", help="processa os arquivos nfcapd pendentes (um ciclo)")
    coleta.add_argument("--max-arquivos", type=_positivo, default=None,
                        help=f"teto de arquivos nesta execucao (padrao {config.COLETOR_MAX_ARQUIVOS})")
    argumentos = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    engine = criar_engine()
    try:
        fonte = FonteLocal() if config.FLOW_LOCAL_PATH else FonteSSH()
        with fonte:
            resultado = coletar(fonte, SessaoRepository(engine), argumentos.max_arquivos)
    finally:
        engine.dispose()
    return 1 if resultado.falha else 0


if __name__ == "__main__":
    sys.exit(main())

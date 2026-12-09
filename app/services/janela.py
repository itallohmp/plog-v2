"""Janela da busca na base: dias x faixa de horas -> trechos de tempo.

Funcao pura. Cada hora selecionada de cada dia e o intervalo [h:00, h+1:00),
exatamente as pastas de hora que o caminho nfdump le hoje; intervalos que
encostam sao unidos, entao o dia inteiro em N dias vira um trecho so e a faixa
22->2 em dias seguidos vira [d 22:00, d+1 03:00).
"""

from datetime import datetime, time, timedelta
from typing import List, Tuple

from app.schemas.flow import FlowQuery

Trecho = Tuple[datetime, datetime]

_UMA_HORA = timedelta(hours=1)


def trechos(query: FlowQuery) -> List[Trecho]:
    """Trechos [inicio, fim) consultados, ordenados, unidos quando encostam."""
    horas = sorted(query.horas())
    unidos: List[Trecho] = []
    for dia in query.dias():
        meia_noite = datetime.combine(dia, time())
        for hora in horas:
            inicio = meia_noite + timedelta(hours=hora)
            fim = inicio + _UMA_HORA
            if unidos and unidos[-1][1] >= inicio:
                unidos[-1] = (unidos[-1][0], max(unidos[-1][1], fim))
            else:
                unidos.append((inicio, fim))
    return unidos

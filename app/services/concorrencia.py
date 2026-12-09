"""Concorrencia de blocos de porta ao longo do tempo (funcoes puras).

Usadas pelo FlowService (caminho nfdump) e pela busca na base, para que pico,
ranking e curva tenham o mesmo significado nos dois. Um intervalo sem
fechamento (bloco ainda aberto) fica ativo ate o fim.
"""

from datetime import datetime
from itertools import groupby
from math import ceil
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.schemas.flow import SeriePonto

Intervalo = Tuple[datetime, Optional[datetime]]
IntervaloProto = Tuple[datetime, Optional[datetime], str]

MAX_PONTOS_SERIE = 2000


def pico(intervalos: Iterable[Intervalo]) -> int:
    """Maximo de intervalos [inicio, fim] ativos ao mesmo tempo.

    Varredura: +1 em cada abertura, -1 em cada fechamento. No mesmo instante o
    fechamento vem antes da abertura, entao um bloco que abre exatamente quando
    outro fecha nao conta como sobreposto (conservador). Sem fechamento: so a
    borda de subida, o bloco fica ativo ate o fim.
    """
    bordas = []
    for inicio, fim in intervalos:
        bordas.append((inicio, 1))
        if fim is not None:
            bordas.append((fim, -1))
    bordas.sort(key=lambda b: (b[0], b[1]))
    atual = maximo = 0
    for _, delta in bordas:
        atual += delta
        if atual > maximo:
            maximo = atual
    return maximo


def reamostrar(pontos: List[SeriePonto], alvo: int) -> List[SeriePonto]:
    """Reduz a serie para ~alvo pontos preservando os picos.

    Divide em baldes contiguos e mantem, de cada balde, o ponto de maior total.
    O primeiro e o ultimo ponto sao sempre mantidos para o eixo nao encolher.
    """
    n = len(pontos)
    if n <= alvo:
        return pontos
    tamanho = ceil(n / alvo)
    resultado = [max(pontos[i : i + tamanho], key=lambda p: p.total) for i in range(0, n, tamanho)]
    if resultado[0].t != pontos[0].t:
        resultado.insert(0, pontos[0])
    if resultado[-1].t != pontos[-1].t:
        resultado.append(pontos[-1])
    return resultado


def curva(intervalos: Iterable[IntervaloProto], max_pontos: int = MAX_PONTOS_SERIE) -> Dict[str, Any]:
    """Curva degrau de blocos ativos, um ponto por instante em que a contagem muda.

    Devolve pontos (total e quebra TCP/UDP/ICMP), inicio, fim, pico (total,
    instante ISO) e se foi reamostrada. O maximo da curva coincide com `pico`.
    """
    bordas: List = []
    for abertura, fechamento, proto in intervalos:
        bordas.append((abertura, 1, proto))
        if fechamento is not None:
            bordas.append((fechamento, -1, proto))

    if not bordas:
        return {"pontos": [], "inicio": None, "fim": None, "pico": (0, None), "truncada": False}

    bordas.sort(key=lambda b: (b[0], b[1]))

    contagem = {"TCP": 0, "UDP": 0, "ICMP": 0}
    total = pico_total = 0
    pico_instante = None
    pontos: List[SeriePonto] = []

    for instante, grupo in groupby(bordas, key=lambda b: b[0]):
        for _, delta, proto in grupo:
            total += delta
            if proto in contagem:
                contagem[proto] += delta
        iso = instante.isoformat()
        pontos.append(SeriePonto(t=iso, total=total, tcp=contagem["TCP"], udp=contagem["UDP"], icmp=contagem["ICMP"]))
        if total > pico_total:
            pico_total = total
            pico_instante = iso

    truncada = len(pontos) > max_pontos
    if truncada:
        pontos = reamostrar(pontos, max_pontos)

    return {
        "pontos": pontos,
        "inicio": pontos[0].t,
        "fim": pontos[-1].t,
        "pico": (pico_total, pico_instante),
        "truncada": truncada,
    }

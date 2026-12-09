"""Campos de uma sessao NAT derivados dos eventos (funcoes puras).

Compartilhados pela tela (FlowService) e pelo coletor da base de sessoes, para
que o protocolo e o bloco gravados no banco sejam os mesmos exibidos hoje.
"""

from typing import Any, Dict, Optional, Tuple

from app.parsers.pcap_parser import _port_block_limits, _protocol_name

PROTOCOLOS_NOMEADOS = frozenset({"ICMP", "TCP", "UDP"})


def preferir_protocolo(*nomes: Optional[str]) -> str:
    """Primeiro protocolo nomeado (TCP/UDP/ICMP); sem nenhum, o primeiro nao vazio.

    Em alocacao de bloco o create costuma vir com proto 0 e o delete com o
    protocolo real: entre os dois, vale o nomeado.
    """
    presentes = [nome for nome in nomes if nome]
    for nome in presentes:
        if nome in PROTOCOLOS_NOMEADOS:
            return nome
    return presentes[0] if presentes else ""


def protocolo_preferido(*eventos: Optional[Dict[str, Any]]) -> str:
    """Protocolo da sessao a partir dos seus eventos, na ordem de preferencia.

    Eventos ausentes (None) sao ignorados. Ex.: (ancora, create, delete).
    """
    return preferir_protocolo(
        *(_protocol_name(evento.get("proto")) for evento in eventos if evento is not None)
    )


def limites_bloco(evento: Dict[str, Any]) -> Tuple[Optional[int], Optional[int]]:
    """(inicio, fim) do bloco de portas; fim = inicio quando ausente ou menor.

    Sem inicio legivel nao ha bloco: (None, None).
    """
    inicio, fim = _port_block_limits(evento)
    if inicio is None:
        return None, None
    if fim is None or fim < inicio:
        fim = inicio
    return inicio, fim

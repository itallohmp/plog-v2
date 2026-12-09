"""Busca de flows lendo a base de sessoes (PLOG_BUSCA_FONTE=base).

Mesma interface publica do FlowService (buscar_flows, detectar_anomalias,
serie_ip) e as mesmas respostas, sem nenhuma chamada SSH/nfdump: o coletor ja
pareou os eventos, e filtro, pagina, resumo e picos sao calculados no banco.
"""

from math import ceil
from typing import List, Optional

from app.core import config
from app.parsers.nat_session import formatar_duracao
from app.repositories.flow_repository import FlowNotFoundError
from app.repositories.sessao_repository import (
    Cobertura,
    FiltroBase,
    LinhaAnomalia,
    LinhaSessao,
    SessaoRepository,
)
from app.schemas.flow import (
    AnomaliaIP,
    AnomaliaProtocolo,
    AnomaliaResponse,
    FlowQuery,
    FlowResponse,
    FlowSession,
    SeriePico,
    SerieResponse,
)
from app.services.concorrencia import MAX_PONTOS_SERIE, curva
from app.services.janela import trechos

# Mesmo tamanho do ranking embutido na resposta da consulta (FlowService).
_ANOMALIA_DASHBOARD_TOP = 10


def _data_label(query: FlowQuery) -> str:
    rotulo = query.data.isoformat()
    if query.data_fim and query.data_fim != query.data:
        rotulo = f"{rotulo} a {query.data_fim.isoformat()}"
    return rotulo


def _filtro(query: FlowQuery) -> FiltroBase:
    """FlowQuery -> filtros do banco. Protocolo vai pelo nome gravado (TCP...)."""
    return FiltroBase(
        trechos=trechos(query),
        ip=query.ip,
        porta=query.porta,
        protocolos=[p.upper() for p in query.protocolo] if query.protocolo else None,
        estados=list(query.status) if query.status else None,
    )


def _bloco_portas(linha: LinhaSessao) -> str:
    """Mesmo texto do _port_block: 'inicio-fim', so 'inicio' ou vazio."""
    if linha.bloco_inicio is None:
        return ""
    if linha.bloco_fim is None or linha.bloco_fim == linha.bloco_inicio:
        return str(linha.bloco_inicio)
    return f"{linha.bloco_inicio}-{linha.bloco_fim}"


def _montar_sessao(linha: LinhaSessao, base_atualizada_ate: str) -> FlowSession:
    """Linha do banco -> registro exibido, com a semantica do caminho antigo.

    A indefinida e gravada como um instante (AD-008), mas segue exibida sem
    fechamento e sem duracao. A aberta recebe verificado_ate = ate onde a base
    esta processada (o selo atual le esse campo).
    """
    fechamento = None if linha.status == "indefinida" else linha.fechamento
    duracao = None
    if linha.abertura is not None and fechamento is not None:
        duracao = (fechamento - linha.abertura).total_seconds()
    inicio = linha.abertura or linha.fechamento
    return FlowSession(
        data=inicio.isoformat() if inicio else None,
        protocolo=linha.protocolo,
        origem=linha.origem,
        nat=linha.ip_nat,
        bloco_portas=_bloco_portas(linha),
        roteador=linha.roteador,
        status=linha.status,
        abertura=linha.abertura.isoformat() if linha.abertura else None,
        fechamento=fechamento.isoformat() if fechamento else None,
        duracao=formatar_duracao(duracao),
        duracao_segundos=duracao,
        verificado_ate=base_atualizada_ate if linha.status == "aberta" else None,
        parcial=linha.parcial,
        eventos=2 if linha.abertura is not None and fechamento is not None else 1,
    )


def _anomalia_ip(linha: LinhaAnomalia) -> AnomaliaIP:
    def metrica(proto: str) -> AnomaliaProtocolo:
        abertas, pico = linha.por_protocolo.get(proto, (0, 0))
        return AnomaliaProtocolo(abertas=abertas, pico=pico)

    return AnomaliaIP(
        origem=linha.origem,
        nat=linha.nat,
        roteador=linha.roteador,
        tcp=metrica("TCP"),
        udp=metrica("UDP"),
        icmp=metrica("ICMP"),
        total_abertas=linha.total_abertas,
        total_pico=linha.total_pico,
    )


class BaseSessoesService:
    def __init__(self, repository: SessaoRepository):
        self.repository = repository

    def _cobertura(self, filtro: FiltroBase) -> Cobertura:
        """Cobertura da base; 404 quando a janela inteira esta fora dela."""
        cobertura = self.repository.cobertura()
        inicio_janela, fim_janela = filtro.trechos[0][0], filtro.trechos[-1][1]
        if cobertura is None or fim_janela <= cobertura.inicio or inicio_janela >= cobertura.fim:
            raise FlowNotFoundError("Sem dados processados para o periodo.")
        return cobertura

    @staticmethod
    def _aviso(filtro: FiltroBase, cobertura: Cobertura) -> Optional[str]:
        if filtro.trechos[-1][1] <= cobertura.fim:
            return None
        return f"Periodo depois de {cobertura.fim:%d/%m/%Y %H:%M} ainda nao processado."

    def buscar_flows(self, query: FlowQuery) -> FlowResponse:
        filtro = _filtro(query)
        cobertura = self._cobertura(filtro)
        atualizada_ate = cobertura.fim.isoformat()

        offset = (query.pagina - 1) * query.tamanho_pagina
        linhas, total = self.repository.buscar(filtro, offset, query.tamanho_pagina)
        return FlowResponse(
            data=_data_label(query),
            total=total,
            pagina=query.pagina,
            total_paginas=max(1, ceil(total / query.tamanho_pagina)) if total else 1,
            registros=[_montar_sessao(linha, atualizada_ate) for linha in linhas],
            resumo=self.repository.resumo(filtro),
            anomalias=self._anomalias_dashboard(filtro, query),
            base_atualizada_ate=atualizada_ate,
            aviso=self._aviso(filtro, cobertura),
        )

    def _anomalias_dashboard(self, filtro: FiltroBase, query: FlowQuery) -> AnomaliaResponse:
        """Ranking compacto da consulta, com o piso e o top 10 do FlowService."""
        limiar = config.ANOMALIA_LIMIAR
        piso = min(config.ANOMALIA_RANKING_MIN, limiar)
        itens = [_anomalia_ip(linha) for linha in self.repository.anomalias(filtro, piso)]
        flagrantes = sum(1 for a in itens if a.total_pico >= limiar or a.total_abertas >= limiar)
        return AnomaliaResponse(
            data=_data_label(query),
            limiar=limiar,
            total_ips=flagrantes,
            itens=itens[:_ANOMALIA_DASHBOARD_TOP],
        )

    def detectar_anomalias(self, query: FlowQuery, limiar=None, top_n=None) -> AnomaliaResponse:
        filtro = _filtro(query)
        self._cobertura(filtro)
        limiar_efetivo = limiar if limiar is not None else config.ANOMALIA_LIMIAR
        itens = [_anomalia_ip(linha) for linha in self.repository.anomalias(filtro, limiar_efetivo)]
        return AnomaliaResponse(
            data=_data_label(query),
            limiar=limiar_efetivo,
            total_ips=len(itens),
            itens=itens[: top_n or config.ANOMALIA_TOP_N],
        )

    def serie_ip(self, query: FlowQuery, ip: str) -> SerieResponse:
        """Curva de blocos de `ip` na janela; o pico bate com o do ranking."""
        filtro = _filtro(query)
        self._cobertura(filtro)
        dados = curva(self.repository.intervalos_da_origem(filtro, ip), MAX_PONTOS_SERIE)
        pico_total, pico_instante = dados["pico"]
        return SerieResponse(
            ip=ip,
            data=_data_label(query),
            inicio=dados["inicio"],
            fim=dados["fim"],
            limiar=config.ANOMALIA_LIMIAR,
            pico=SeriePico(total=pico_total, instante=pico_instante),
            pontos=dados["pontos"],
            truncada=dados["truncada"],
        )

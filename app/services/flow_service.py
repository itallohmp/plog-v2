from collections import defaultdict
from datetime import date, datetime, timedelta
from math import ceil
from typing import Any, Dict, List

from app.core import config
from app.parsers.nat_session import (
    CorrelacaoResultado,
    Sessao,
    chave_sessao,
    classificar_evento,
    correlacionar,
    formatar_duracao,
    timestamp_evento,
)
from app.parsers.campos_sessao import protocolo_preferido
from app.services.concorrencia import MAX_PONTOS_SERIE, curva, pico, reamostrar
from app.parsers.pcap_parser import normalize_pcap_event, pcap_event_matches
from app.repositories.flow_repository import (
    FlowNotFoundError,
    FlowQueryError,
    FlowRepository,
)
from app.schemas.flow import (
    AnomaliaIP,
    AnomaliaProtocolo,
    AnomaliaResponse,
    FlowQuery,
    FlowResponse,
    FlowResumo,
    FlowSession,
    SeriePico,
    SeriePonto,
    SerieResponse,
)

# Quantos IPs anomalos acompanham a resposta da consulta (secao do dashboard).
_ANOMALIA_DASHBOARD_TOP = 10

# Teto de pontos na serie do modal de picos; acima disso reamostra preservando
# os maximos (mantem os picos visiveis sem SVG gigante).
_SERIE_MAX_PONTOS = MAX_PONTOS_SERIE


def _protocolo_display(sessao: Sessao) -> str:
    """Protocolo exibido da sessao: o da ancora, ou o nomeado entre create e
    delete quando o da ancora nao e TCP/UDP/ICMP (proto 0 na alocacao)."""
    return protocolo_preferido(sessao.ancora, sessao.evento_create, sessao.evento_delete)


def _montar_sessao(sessao: Sessao) -> FlowSession:
    """Converte uma Sessao correlacionada no registro exibido (FlowSession)."""
    base = normalize_pcap_event(sessao.ancora)
    abertura = sessao.abertura.isoformat() if sessao.abertura else None
    fechamento = sessao.fechamento.isoformat() if sessao.fechamento else None

    return FlowSession(
        data=base["data"],
        evento=base["evento"],
        protocolo=_protocolo_display(sessao),
        origem=base["origem"],
        nat=base["nat"],
        porta_origem=base["porta_origem"],
        porta_destino=base["porta_destino"],
        bloco_portas=base["bloco_portas"],
        destino=base["destino"],
        destino_final=base["destino_final"],
        roteador=base["roteador"],
        status=sessao.status,
        abertura=abertura,
        fechamento=fechamento,
        duracao=formatar_duracao(sessao.duracao_segundos),
        duracao_segundos=sessao.duracao_segundos,
        verificado_ate=sessao.verificado_ate,
        parcial=sessao.parcial,
        eventos=sessao.eventos,
    )


class FlowService:
    def __init__(self, repository: FlowRepository):
        self.repository = repository

    def buscar_flows(self, query: FlowQuery) -> FlowResponse:
        sessoes = self._coletar_sessoes(query)

        total = len(sessoes)
        total_paginas = max(1, ceil(total / query.tamanho_pagina)) if total else 1

        inicio = (query.pagina - 1) * query.tamanho_pagina
        fim = inicio + query.tamanho_pagina
        registros = [_montar_sessao(s) for s in sessoes[inicio:fim]]

        return FlowResponse(
            data=self._data_label(query),
            total=total,
            pagina=query.pagina,
            total_paginas=total_paginas,
            registros=registros,
            # Resumo sobre TODAS as sessoes do filtro, nao so a pagina: o painel
            # reflete o conjunto inteiro sem uma segunda passada no nfdump.
            resumo=self._resumir(sessoes),
            # Ranking de blocos por IP na mesma passada, para a secao do dashboard.
            anomalias=self._anomalias_dashboard(sessoes, query),
        )

    @staticmethod
    def _data_label(query: FlowQuery) -> str:
        data_label = query.data.isoformat()
        if query.data_fim and query.data_fim != query.data:
            data_label = f"{data_label} a {query.data_fim.isoformat()}"
        return data_label

    def _coletar_sessoes(self, query: FlowQuery) -> List[Sessao]:
        """Sessoes correlacionadas que casam o filtro, ja resolvidas e filtradas
        por estado. Base comum da tabela paginada e do resumo agregado."""
        porta = str(query.porta) if query.porta is not None else None
        protocolos = query.protocolos_numericos()
        dias = query.dias()
        horas = query.horas()

        filtrados: List[Dict[str, Any]] = []
        dias_encontrados = 0

        for dia in dias:
            try:
                brutos = self.repository.fetch_raw_flows(dia, horas)
            except FlowNotFoundError:
                # Em consultas por intervalo, dias sem dados sao ignorados;
                # a consulta so falha se nenhum dia tiver dados.
                if len(dias) == 1:
                    raise
                continue

            dias_encontrados += 1
            dia_iso = dia.isoformat()
            filtrados.extend(
                evento
                for evento in brutos
                if pcap_event_matches(
                    evento,
                    ip=query.ip,
                    porta=porta,
                    data=dia_iso,
                    protocolos=protocolos,
                )
            )

        if dias_encontrados == 0:
            raise FlowNotFoundError(
                "Nenhum dado encontrado para o intervalo de datas informado."
            )

        # Correlaciona ANTES de paginar: create e delete de uma mesma sessao
        # precisam estar juntos, o que nao aconteceria se fatiassemos primeiro.
        resultado = correlacionar(filtrados)
        self._resolver_pendentes(resultado, dias[-1])
        self._casar_orfaos_para_tras(resultado, dias[0])

        # Filtro por estado APOS a resolucao: uma pendente fechada pelo
        # lookahead ja conta como "fechada" aqui.
        sessoes = resultado.sessoes
        estados = query.estados_filtro()
        if estados is not None:
            sessoes = [s for s in sessoes if s.status in estados]
        return sessoes

    @staticmethod
    def _resumir(sessoes: List[Sessao]) -> FlowResumo:
        """Agrega o conjunto inteiro: contagem por estado, parciais, duracao
        media (so sessoes com duracao) e quebra por protocolo."""
        abertas = fechadas = indefinidas = parciais = 0
        soma_segundos = 0.0
        com_duracao = 0
        por_protocolo: Dict[str, int] = {}

        for sessao in sessoes:
            if sessao.status == "aberta":
                abertas += 1
            elif sessao.status == "fechada":
                fechadas += 1
            else:
                indefinidas += 1

            if sessao.parcial:
                parciais += 1

            if sessao.duracao_segundos is not None:
                soma_segundos += sessao.duracao_segundos
                com_duracao += 1

            proto = _protocolo_display(sessao)
            por_protocolo[proto] = por_protocolo.get(proto, 0) + 1

        media = soma_segundos / com_duracao if com_duracao else None

        return FlowResumo(
            total=len(sessoes),
            abertas=abertas,
            fechadas=fechadas,
            indefinidas=indefinidas,
            parciais=parciais,
            duracao_media_segundos=media,
            duracao_media=formatar_duracao(media),
            por_protocolo=por_protocolo,
        )

    @staticmethod
    def _pico_concorrencia(intervalos: List) -> int:
        """Maximo de blocos sobrepostos ao mesmo tempo (ver concorrencia.pico)."""
        return pico(intervalos)

    @classmethod
    def _agregar_anomalias(cls, sessoes: List[Sessao], limiar: int) -> List[AnomaliaIP]:
        """Agrupa as sessoes por IP local e ranqueia por blocos ativos.

        Por protocolo e no total, conta blocos abertos (sem fechamento) e o pico
        de concorrencia na janela. Retorna os IPs cujo pico OU abertos alcancam o
        limiar, do mais critico ao menos. Indefinida nao e bloco (evento avulso).
        """
        dados: Dict[str, Dict[str, Any]] = defaultdict(
            lambda: {
                "nat": None,
                "roteador": None,
                "abertas": defaultdict(int),
                "intervalos": defaultdict(list),
                "intervalos_total": [],
            }
        )
        for sessao in sessoes:
            if sessao.status == "indefinida":
                continue
            base = normalize_pcap_event(sessao.ancora)
            origem = base.get("origem")
            if not origem:
                continue
            proto = _protocolo_display(sessao)
            grupo = dados[origem]
            if grupo["nat"] is None:
                grupo["nat"] = base.get("nat")
                grupo["roteador"] = base.get("roteador")
            if sessao.status == "aberta":
                grupo["abertas"][proto] += 1
            if sessao.abertura is not None:
                # Bloco aberto (fechamento None) fica ativo ate o fim da janela.
                intervalo = (sessao.abertura, sessao.fechamento)
                grupo["intervalos"][proto].append(intervalo)
                grupo["intervalos_total"].append(intervalo)

        itens: List[AnomaliaIP] = []
        for origem, grupo in dados.items():
            total_abertas = sum(grupo["abertas"].values())
            total_pico = cls._pico_concorrencia(grupo["intervalos_total"])
            if total_pico < limiar and total_abertas < limiar:
                continue

            def metrica(proto: str) -> AnomaliaProtocolo:
                return AnomaliaProtocolo(
                    abertas=grupo["abertas"].get(proto, 0),
                    pico=cls._pico_concorrencia(grupo["intervalos"].get(proto, [])),
                )

            itens.append(
                AnomaliaIP(
                    origem=origem,
                    nat=grupo["nat"],
                    roteador=grupo["roteador"],
                    tcp=metrica("TCP"),
                    udp=metrica("UDP"),
                    icmp=metrica("ICMP"),
                    total_abertas=total_abertas,
                    total_pico=total_pico,
                )
            )

        itens.sort(key=lambda a: (a.total_pico, a.total_abertas), reverse=True)
        return itens

    def detectar_anomalias(
        self, query: FlowQuery, limiar=None, top_n=None
    ) -> AnomaliaResponse:
        """Relatorio de anomalias sobre a janela (endpoint dedicado)."""
        limiar_efetivo = limiar if limiar is not None else config.ANOMALIA_LIMIAR
        limite_n = top_n or config.ANOMALIA_TOP_N
        itens = self._agregar_anomalias(self._coletar_sessoes(query), limiar_efetivo)
        return AnomaliaResponse(
            data=self._data_label(query),
            limiar=limiar_efetivo,
            total_ips=len(itens),
            itens=itens[:limite_n],
        )

    @staticmethod
    def _reamostrar_serie(pontos: List[SeriePonto], alvo: int) -> List[SeriePonto]:
        """Reduz a serie preservando os picos (ver concorrencia.reamostrar)."""
        return reamostrar(pontos, alvo)

    @classmethod
    def _serie_concorrencia(cls, sessoes: List[Sessao], ip: str) -> Dict[str, Any]:
        """Curva de concorrencia de blocos do IP `ip` ao longo da janela.

        So conta sessoes cujo `origem` e o proprio IP: o filtro da consulta casa
        o IP tambem em NAT/destino/roteador, entao aqui refinamos para os blocos
        alocados a partir dele (mesma regra do ranking, que agrupa por origem).
        Bloco aberto so tem a borda de subida (ver concorrencia.curva).
        """
        intervalos = []
        for sessao in sessoes:
            if sessao.status == "indefinida" or sessao.abertura is None:
                continue
            if normalize_pcap_event(sessao.ancora).get("origem") != ip:
                continue
            intervalos.append((sessao.abertura, sessao.fechamento, _protocolo_display(sessao)))
        return curva(intervalos, _SERIE_MAX_PONTOS)

    def serie_ip(self, query: FlowQuery, ip: str) -> SerieResponse:
        """Serie temporal de blocos alocados por um IP local (modal do ranking).

        Reusa a mesma coleta filtrada da consulta (o `ip` ja restringe o fetch),
        depois monta a curva de concorrencia so com os blocos de `origem == ip`.
        """
        dados = self._serie_concorrencia(self._coletar_sessoes(query), ip)
        pico_total, pico_instante = dados["pico"]
        return SerieResponse(
            ip=ip,
            data=self._data_label(query),
            inicio=dados["inicio"],
            fim=dados["fim"],
            limiar=config.ANOMALIA_LIMIAR,
            pico=SeriePico(total=pico_total, instante=pico_instante),
            pontos=dados["pontos"],
            truncada=dados["truncada"],
        )

    def _anomalias_dashboard(
        self, sessoes: List[Sessao], query: FlowQuery
    ) -> AnomaliaResponse:
        """Ranking compacto embutido na resposta da consulta (sempre presente).

        Lista os maiores consumidores a partir do piso do ranking (ex.: pico >= 2),
        para o painel ser util mesmo sem anomalia. `limiar` continua sendo o de
        anomalia (para o destaque) e `total_ips` conta so os que o alcancam.
        """
        limiar = config.ANOMALIA_LIMIAR
        piso = min(config.ANOMALIA_RANKING_MIN, limiar)
        itens = self._agregar_anomalias(sessoes, piso)
        flagrantes = sum(
            1
            for a in itens
            if a.total_pico >= limiar or a.total_abertas >= limiar
        )
        return AnomaliaResponse(
            data=self._data_label(query),
            limiar=limiar,
            total_ips=flagrantes,
            itens=itens[:_ANOMALIA_DASHBOARD_TOP],
        )

    def _resolver_pendentes(
        self, resultado: CorrelacaoResultado, ultimo_dia: date
    ) -> None:
        """Verifica, alem da janela, se as sessoes abertas ja fecharam.

        Consulta o nfdump filtrado pelas chaves pendentes no range (dia seguinte
        -> hoje). As que casarem um delete viram fechadas; as demais ficam
        abertas com verificado_ate = hoje. Desligavel por PLOG_NAT_LOOKAHEAD.
        """
        pendentes = resultado.pendentes
        if not pendentes or not config.NAT_LOOKAHEAD_ATIVO:
            return

        hoje = date.today()
        inicio = ultimo_dia + timedelta(days=1)
        # A janela consultada ja foi verificada ate o seu ultimo dia.
        verificado_ate = ultimo_dia

        if inicio <= hoje:
            max_dias = max(1, config.NAT_LOOKAHEAD_MAX_DIAS)
            fim = min(hoje, inicio + timedelta(days=max_dias - 1))

            chaves: List = []
            vistas = set()
            for sessao in pendentes:
                if sessao.chave not in vistas:
                    vistas.add(sessao.chave)
                    chaves.append(sessao.chave)
                if len(chaves) >= config.NAT_LOOKAHEAD_MAX_CHAVES:
                    break
            try:
                extras = self.repository.fetch_flows_por_chave(chaves, inicio, fim)
            except (FlowNotFoundError, FlowQueryError):
                # Falha no lookahead nunca derruba a consulta principal: as
                # sessoes apenas permanecem abertas ate o dia ja verificado.
                extras = []
            self._fechar_com_extras(pendentes, extras)
            verificado_ate = fim

        rotulo = verificado_ate.isoformat()
        for sessao in pendentes:
            if sessao.status == "aberta":
                sessao.verificado_ate = rotulo

    @staticmethod
    def _fechar_com_extras(
        pendentes: List[Sessao], extras: List[Dict[str, Any]]
    ) -> None:
        por_chave: Dict[Any, List[Sessao]] = defaultdict(list)
        for sessao in pendentes:
            por_chave[sessao.chave].append(sessao)

        deletes = []
        for evento in extras:
            if classificar_evento(evento) != "delete":
                continue
            chave = chave_sessao(evento)
            ts = timestamp_evento(evento)
            if ts is not None and chave in por_chave:
                deletes.append((ts, chave, evento))

        # Processa em ordem cronologica para casar cada delete com a sessao certa.
        deletes.sort(key=lambda d: d[0])
        for ts, chave, evento in deletes:
            candidatas = [
                s
                for s in por_chave[chave]
                if s.status == "aberta" and (s.abertura is None or s.abertura <= ts)
            ]
            if not candidatas:
                continue
            # LIFO, coerente com correlacionar: fecha a de abertura mais recente.
            alvo = max(candidatas, key=lambda s: s.abertura or datetime.min)
            alvo.fechar(ts, evento)

    def _casar_orfaos_para_tras(
        self, resultado: CorrelacaoResultado, primeiro_dia: date
    ) -> None:
        """Espelho do lookahead, PARA TRAS: completa deletes orfaos com o create.

        Um delete que aparece na janela sem create par (create ocorreu antes do
        primeiro dia) fica "parcial" apos correlacionar — fechada, mas sem
        abertura nem duracao. Aqui consultamos os dias anteriores, filtrado pela
        chave, achamos o create e completamos a sessao. Desligavel por
        PLOG_NAT_LOOKBEHIND; falha nunca derruba a consulta principal.
        """
        if not config.NAT_LOOKBEHIND_ATIVO:
            return

        orfaos = [
            s
            for s in resultado.sessoes
            if s.abertura is None
            and s.evento_delete is not None
            and s.chave is not None
        ]
        if not orfaos:
            return

        chaves: List = []
        vistas = set()
        for sessao in orfaos:
            if sessao.chave not in vistas:
                vistas.add(sessao.chave)
                chaves.append(sessao.chave)
            if len(chaves) >= config.NAT_LOOKAHEAD_MAX_CHAVES:
                break

        max_dias = max(1, config.NAT_LOOKBEHIND_MAX_DIAS)
        fim = primeiro_dia - timedelta(days=1)
        inicio = primeiro_dia - timedelta(days=max_dias)
        try:
            extras = self.repository.fetch_flows_por_chave(chaves, inicio, fim)
        except (FlowNotFoundError, FlowQueryError):
            # Falha no lookbehind nunca derruba a consulta: os deletes orfaos
            # apenas continuam parciais (abertura desconhecida).
            extras = []
        self._abrir_com_extras(orfaos, extras, primeiro_dia)

    @staticmethod
    def _abrir_com_extras(
        orfaos: List[Sessao], extras: List[Dict[str, Any]], primeiro_dia: date
    ) -> None:
        """Casa cada delete orfao com o create aberto mais recente antes da janela.

        Reconstroi, por chave, a PILHA de creates ainda abertos ao ENTRAR na
        janela (create empilha, delete desempilha — a mesma LIFO do
        correlacionar) e fecha os orfaos, do mais antigo ao mais novo, com o
        topo da pilha. So considera eventos anteriores ao primeiro dia: no modo
        local a consulta por chave nao filtra por data, e um evento da propria
        janela nao pode entrar na reconstrucao do passado.
        """
        eventos_por_chave: Dict[Any, List] = defaultdict(list)
        for evento in extras:
            classe = classificar_evento(evento)
            if classe not in ("create", "delete"):
                continue
            chave = chave_sessao(evento)
            ts = timestamp_evento(evento)
            if chave is None or ts is None or ts.date() >= primeiro_dia:
                continue
            eventos_por_chave[chave].append((ts, classe, evento))

        # Creates que seguem abertos por chave ao fim da pre-janela.
        abertos_por_chave: Dict[Any, List] = {}
        for chave, eventos in eventos_por_chave.items():
            eventos.sort(key=lambda e: e[0])
            pilha: List = []
            for ts, classe, evento in eventos:
                if classe == "create":
                    pilha.append((ts, evento))
                elif pilha:  # delete fecha o create mais recente ainda aberto
                    pilha.pop()
            abertos_por_chave[chave] = pilha

        orfaos_por_chave: Dict[Any, List[Sessao]] = defaultdict(list)
        for sessao in orfaos:
            orfaos_por_chave[sessao.chave].append(sessao)

        for chave, lista in orfaos_por_chave.items():
            pilha = abertos_por_chave.get(chave)
            if not pilha:
                continue
            lista.sort(key=lambda s: s.fechamento or datetime.min)
            for sessao in lista:
                if not pilha:
                    break
                ts_create, evento_create = pilha.pop()
                sessao.abertura = ts_create
                sessao.evento_create = evento_create
                sessao.parcial = False
                sessao.eventos += 1

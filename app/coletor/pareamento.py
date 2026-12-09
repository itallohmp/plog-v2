"""Pareamento dos eventos de um arquivo nfcapd com as sessoes da base.

Funcao pura (sem I/O): recebe os eventos do arquivo, as sessoes abertas e as
parciais recentes das mesmas chaves (lidas do banco pelo repositorio) e devolve
um Plano do que gravar. O repositorio aplica o plano numa transacao so.

Regras (spec base-sessoes, Coletor AC1-AC6 e AC14):
- eventos na ordem real (horario parseado; empate pela ordem no arquivo);
- create abre; delete fecha, entre as abertas da chave com abertura <= horario,
  a de abertura mais recente (LIFO), sejam elas do banco ou do proprio arquivo;
- delete sem candidata vira sessao parcial (fechada, abertura desconhecida);
- create cuja chave tem uma parcial com fechamento ate `folga` depois dele, sem
  outra aberta da chave nesse intervalo, completa essa parcial (parcial
  vizinha: arquivos vizinhos se cruzam ~1 s, entao o delete pode ser lido antes
  do seu create);
- evento nao classificavel, sem chave valida ou sem horario legivel vira
  sessao indefinida com os campos legiveis, gravada como um instante
  (fechamento = abertura, AD-008).
"""

import ipaddress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Mapping, Optional

from app.parsers.campos_sessao import limites_bloco, preferir_protocolo, protocolo_preferido
from app.parsers.nat_session import ChaveSessao, chave_sessao, classificar_evento, timestamp_evento
from app.parsers.pcap_parser import _as_int, _first_value


@dataclass(frozen=True)
class SessaoAberta:
    """Sessao aberta no banco, candidata a ser fechada por um delete do arquivo."""

    id: int
    abertura: datetime
    protocolo: str


@dataclass(frozen=True)
class SessaoParcial:
    """Parcial recente no banco (delete sem create), candidata a parcial vizinha."""

    id: int
    fechamento: datetime
    protocolo: str


@dataclass
class NovaSessao:
    """Linha nova da tabela sessoes."""

    status: str  # "aberta" | "fechada" | "indefinida"
    roteador: Optional[str]
    origem: Optional[str]
    ip_nat: Optional[str]
    bloco_inicio: Optional[int]
    bloco_tamanho: Optional[int]
    bloco_fim: Optional[int]
    protocolo: str
    abertura: Optional[datetime]
    fechamento: Optional[datetime] = None
    parcial: bool = False
    ordem: int = 0  # indice do evento que a criou, para gravar em ordem estavel

    @property
    def chave(self) -> Optional[ChaveSessao]:
        if self.status == "indefinida":
            return None
        return (self.roteador, self.origem, self.ip_nat, self.bloco_inicio, self.bloco_tamanho)


@dataclass(frozen=True)
class Fechamento:
    """Fecha uma sessao aberta do banco."""

    id: int
    fechamento: datetime
    protocolo: str


@dataclass(frozen=True)
class Completar:
    """Completa uma parcial do banco com a abertura do create (parcial vizinha)."""

    id: int
    abertura: datetime
    protocolo: str


@dataclass
class Contagem:
    """Contadores do arquivo (vao para a tabela arquivos e para o log).

    creates/deletes contam os eventos pareaveis; parciais e indefinidos contam
    as sessoes novas desses tipos que o plano grava.
    """

    eventos: int = 0
    creates: int = 0
    deletes: int = 0
    parciais: int = 0
    indefinidos: int = 0


@dataclass
class Plano:
    novas: List[NovaSessao] = field(default_factory=list)
    fechamentos: List[Fechamento] = field(default_factory=list)
    completar: List[Completar] = field(default_factory=list)
    contagem: Contagem = field(default_factory=Contagem)


@dataclass
class _Aberta:
    """Item da pilha de uma chave: aberta do banco (id) ou do arquivo (nova)."""

    abertura: datetime
    protocolo: str
    id: Optional[int] = None
    nova: Optional[NovaSessao] = None


@dataclass
class _Parcial:
    fechamento: datetime
    protocolo: str
    id: Optional[int] = None
    nova: Optional[NovaSessao] = None


def _ip(valor: Any) -> Optional[str]:
    """IP normalizado (como o PostgreSQL devolve um inet), ou None se invalido."""
    if valor in (None, ""):
        return None
    try:
        return str(ipaddress.ip_address(str(valor).strip()))
    except ValueError:
        return None


def _chave_valida(evento: Dict[str, Any]) -> Optional[ChaveSessao]:
    """chave_sessao com os IPs validados e normalizados; None se algum e invalido."""
    chave = chave_sessao(evento)
    if chave is None:
        return None
    roteador, origem, nat, inicio, tamanho = chave
    origem_ok, nat_ok = _ip(origem), _ip(nat)
    roteador_ok = _ip(roteador) if roteador else None
    if origem_ok is None or nat_ok is None or (roteador and roteador_ok is None):
        return None
    return (roteador_ok, origem_ok, nat_ok, inicio, tamanho)


def _nova(evento: Dict[str, Any], indice: int, status: str, chave: Optional[ChaveSessao], **campos) -> NovaSessao:
    inicio, fim = limites_bloco(evento)
    if chave is not None:
        roteador, origem, nat = chave[0], chave[1], chave[2]
    else:
        roteador = _ip(_first_value(evento, ("ip4_router", "router")))
        origem = _ip(_first_value(evento, ("src4_addr", "src6_addr", "src_addr")))
        nat = _ip(_first_value(evento, ("src4_xlt_ip", "src_xlt_ip", "xlate_src_ip")))
    return NovaSessao(
        status=status,
        roteador=roteador,
        origem=origem,
        ip_nat=nat,
        bloco_inicio=inicio,
        bloco_tamanho=_as_int(evento.get("pblock_size")),
        bloco_fim=fim,
        protocolo=protocolo_preferido(evento),
        ordem=indice,
        **campos,
    )


@dataclass
class ChavesDoArquivo:
    """O que o ciclo precisa ler do banco antes de planejar um arquivo."""

    de_deletes: set = field(default_factory=set)
    de_creates: set = field(default_factory=set)
    primeiro_create: Optional[datetime] = None


def chaves_do_arquivo(eventos: List[Dict[str, Any]]) -> ChavesDoArquivo:
    """Chaves dos deletes (para buscar as abertas) e dos creates (para as
    parciais vizinhas), com o horario do create mais antigo."""
    resultado = ChavesDoArquivo()
    for evento in eventos:
        classe = classificar_evento(evento)
        if classe not in ("create", "delete"):
            continue
        chave = _chave_valida(evento)
        ts = timestamp_evento(evento)
        if chave is None or ts is None:
            continue
        if classe == "delete":
            resultado.de_deletes.add(chave)
        else:
            resultado.de_creates.add(chave)
            if resultado.primeiro_create is None or ts < resultado.primeiro_create:
                resultado.primeiro_create = ts
    return resultado


def planejar(
    eventos: List[Dict[str, Any]],
    abertas: Optional[Mapping[ChaveSessao, Iterable[SessaoAberta]]] = None,
    parciais: Optional[Mapping[ChaveSessao, Iterable[SessaoParcial]]] = None,
    folga: timedelta = timedelta(seconds=60),
) -> Plano:
    """Plano de gravacao dos eventos de um arquivo (ver regras no topo do modulo)."""
    plano = Plano()
    plano.contagem.eventos = len(eventos)

    pilhas: Dict[ChaveSessao, List[_Aberta]] = {}
    for chave, lista in (abertas or {}).items():
        pilhas[chave] = [
            _Aberta(abertura=s.abertura, protocolo=s.protocolo, id=s.id)
            for s in sorted(lista, key=lambda s: s.abertura)
        ]
    orfas: Dict[ChaveSessao, List[_Parcial]] = {}
    for chave, lista in (parciais or {}).items():
        orfas[chave] = [_Parcial(fechamento=p.fechamento, protocolo=p.protocolo, id=p.id) for p in lista]

    anotados = []
    for indice, evento in enumerate(eventos):
        classe = classificar_evento(evento)
        chave = _chave_valida(evento)
        ts = timestamp_evento(evento)
        pareavel = classe in ("create", "delete") and chave is not None and ts is not None
        anotados.append((ts or datetime.min, indice, evento, classe, chave, ts, pareavel))
    anotados.sort(key=lambda a: (a[0], a[1]))

    for _, indice, evento, classe, chave, ts, pareavel in anotados:
        if not pareavel:
            # Indefinida e um instante (AD-008): fechamento = abertura.
            plano.novas.append(_nova(evento, indice, "indefinida", None, abertura=ts, fechamento=ts))
            continue

        protocolo = protocolo_preferido(evento)
        pilha = pilhas.setdefault(chave, [])

        if classe == "create":
            plano.contagem.creates += 1
            vizinha = _parcial_vizinha(orfas.get(chave, []), pilha, ts, folga)
            if vizinha is not None:
                orfas[chave].remove(vizinha)
                escolhido = preferir_protocolo(protocolo, vizinha.protocolo)
                if vizinha.id is not None:
                    plano.completar.append(Completar(id=vizinha.id, abertura=ts, protocolo=escolhido))
                else:
                    vizinha.nova.abertura = ts
                    vizinha.nova.parcial = False
                    vizinha.nova.protocolo = escolhido
                continue
            nova = _nova(evento, indice, "aberta", chave, abertura=ts)
            plano.novas.append(nova)
            pilha.append(_Aberta(abertura=ts, protocolo=nova.protocolo, nova=nova))
            continue

        plano.contagem.deletes += 1
        alvo = _mais_recente_ate(pilha, ts)
        if alvo is None:
            nova = _nova(evento, indice, "fechada", chave, abertura=None, fechamento=ts, parcial=True)
            plano.novas.append(nova)
            orfas.setdefault(chave, []).append(_Parcial(fechamento=ts, protocolo=nova.protocolo, nova=nova))
            continue
        pilha.remove(alvo)
        escolhido = preferir_protocolo(alvo.protocolo, protocolo)
        if alvo.id is not None:
            plano.fechamentos.append(Fechamento(id=alvo.id, fechamento=ts, protocolo=escolhido))
        else:
            alvo.nova.status = "fechada"
            alvo.nova.fechamento = ts
            alvo.nova.protocolo = escolhido

    plano.contagem.parciais = sum(1 for n in plano.novas if n.parcial)
    plano.contagem.indefinidos = sum(1 for n in plano.novas if n.status == "indefinida")
    return plano


def _mais_recente_ate(pilha: List[_Aberta], ts: datetime) -> Optional[_Aberta]:
    """Aberta da chave com abertura <= ts e abertura mais recente (LIFO).

    No empate de abertura vence a empilhada por ultimo.
    """
    alvo = None
    for item in pilha:
        if item.abertura <= ts and (alvo is None or item.abertura >= alvo.abertura):
            alvo = item
    return alvo


def _parcial_vizinha(
    candidatas: List[_Parcial], pilha: List[_Aberta], ts: datetime, folga: timedelta
) -> Optional[_Parcial]:
    """Parcial da chave que fechou entre o create e create + folga (a mais proxima).

    Recusa se alguma aberta da chave ja estava aberta ate o fechamento da
    parcial: aquele delete pode ser dela, e na duvida nao se junta nada.
    """
    melhor = None
    for parcial in candidatas:
        if not (ts <= parcial.fechamento <= ts + folga):
            continue
        if any(item.abertura <= parcial.fechamento for item in pilha):
            continue
        if melhor is None or parcial.fechamento < melhor.fechamento:
            melhor = parcial
    return melhor

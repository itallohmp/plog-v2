from datetime import date
from functools import lru_cache
from typing import Callable, List, Optional, Union

from app.core import config
from app.core.security import verificar_token_acesso
from app.database.sessoes import criar_engine
from app.models.user import User
from app.repositories.flow_repository import (
    FlowNotFoundError,
    FlowQueryError,
    FlowRepository,
)
from app.repositories.sessao_repository import (
    BaseIndisponivelError,
    ConsultaGrandeError,
    SessaoRepository,
)
from app.schemas.flow import (
    AnomaliaResponse,
    FlowQuery,
    FlowResponse,
    SerieResponse,
)
from app.services.base_service import BaseSessoesService
from app.services.flow_service import FlowService
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import ValidationError

router = APIRouter()


def get_flow_repository() -> FlowRepository:
    return FlowRepository()


ServicoBusca = Union[FlowService, BaseSessoesService]


@lru_cache(maxsize=1)
def _engine_sessoes():
    """Um pool so para o processo: criado na primeira busca na base."""
    return criar_engine()


def get_fonte_busca() -> str:
    return config.BUSCA_FONTE


def get_sessao_repository() -> SessaoRepository:
    if not config.SESSOES_DATABASE_URL:
        raise HTTPException(
            status_code=503,
            detail="Base de sessoes nao configurada (PLOG_SESSOES_DATABASE_URL).",
        )
    return SessaoRepository(_engine_sessoes())


def get_flow_service(fonte: str = Depends(get_fonte_busca)) -> ServicoBusca:
    """PLOG_BUSCA_FONTE escolhe a fonte: a base (PostgreSQL) ou o nfdump.

    Os dois servicos tem a mesma interface publica, entao as rotas nao mudam.
    """
    if fonte == "base":
        return BaseSessoesService(get_sessao_repository())
    return FlowService(get_flow_repository())


def _executar(chamada: Callable):
    """Chama o servico e traduz as falhas conhecidas no corpo de erro das rotas."""
    try:
        return chamada()
    except FlowNotFoundError as exc:
        return JSONResponse({"erro": str(exc)}, status_code=404)
    except BaseIndisponivelError as exc:
        return JSONResponse({"erro": str(exc)}, status_code=503)
    except ConsultaGrandeError as exc:
        return JSONResponse({"erro": str(exc)}, status_code=504)
    except FlowQueryError as exc:
        return JSONResponse(
            {"erro": "Falha ao consultar flows", "detalhes": str(exc)},
            status_code=502,
        )
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"erro": str(exc)}, status_code=500)


@router.get("/flows", response_model=FlowResponse)
def listar_flows(
    data: date = Query(..., description="Data inicial dos flows (YYYY-MM-DD)"),
    data_fim: Optional[date] = Query(
        None, description="Data final do intervalo (YYYY-MM-DD, opcional)"
    ),
    ip: Optional[str] = Query(None, description="IP para filtrar"),
    porta: Optional[int] = Query(None, ge=0, le=65535),
    protocolo: Optional[List[str]] = Query(
        None, description="Protocolos: tcp, udp e/ou icmp (repetivel; vazio = todos)"
    ),
    status: Optional[List[str]] = Query(
        None, description="Estados: aberta, fechada e/ou indefinida (repetivel)"
    ),
    hora_de: Optional[int] = Query(None, ge=0, le=23),
    hora_ate: Optional[int] = Query(None, ge=0, le=23),
    pagina: int = Query(1, ge=1),
    tamanho_pagina: int = Query(100, ge=1, le=1000),
    # O login vem antes do servico: sem token responde 401 antes de tocar a base.
    usuario: User = Depends(verificar_token_acesso),
    service: ServicoBusca = Depends(get_flow_service),
):
    try:
        query = FlowQuery(
            data=data,
            data_fim=data_fim,
            ip=ip,
            porta=porta,
            protocolo=protocolo,
            status=status,
            hora_de=hora_de,
            hora_ate=hora_ate,
            pagina=pagina,
            tamanho_pagina=tamanho_pagina,
        )
    except ValidationError as exc:
        return JSONResponse(
            {
                "erro": "Parametros invalidos",
                "detalhes": jsonable_encoder(exc.errors()),
            },
            status_code=422,
        )

    return _executar(lambda: service.buscar_flows(query))


@router.get("/flows/anomalias", response_model=AnomaliaResponse)
def listar_anomalias(
    data: date = Query(..., description="Data inicial (YYYY-MM-DD)"),
    data_fim: Optional[date] = Query(None, description="Data final (opcional)"),
    ip: Optional[str] = Query(None, description="Filtra por um IP de origem"),
    hora_de: Optional[int] = Query(None, ge=0, le=23),
    hora_ate: Optional[int] = Query(None, ge=0, le=23),
    limiar: Optional[int] = Query(
        None, ge=1, description="Blocos simultaneos minimos para listar o IP"
    ),
    # O login vem antes do servico: sem token responde 401 antes de tocar a base.
    usuario: User = Depends(verificar_token_acesso),
    service: ServicoBusca = Depends(get_flow_service),
):
    try:
        # Sem filtro de protocolo/estado: o relatorio conta todos os blocos.
        query = FlowQuery(
            data=data,
            data_fim=data_fim,
            ip=ip,
            hora_de=hora_de,
            hora_ate=hora_ate,
        )
    except ValidationError as exc:
        return JSONResponse(
            {
                "erro": "Parametros invalidos",
                "detalhes": jsonable_encoder(exc.errors()),
            },
            status_code=422,
        )

    return _executar(lambda: service.detectar_anomalias(query, limiar=limiar))


@router.get("/flows/anomalias/serie", response_model=SerieResponse)
def serie_anomalia(
    ip: str = Query(..., description="IP local para a serie de picos"),
    data: date = Query(..., description="Data inicial (YYYY-MM-DD)"),
    data_fim: Optional[date] = Query(None, description="Data final (opcional)"),
    hora_de: Optional[int] = Query(None, ge=0, le=23),
    hora_ate: Optional[int] = Query(None, ge=0, le=23),
    # O login vem antes do servico: sem token responde 401 antes de tocar a base.
    usuario: User = Depends(verificar_token_acesso),
    service: ServicoBusca = Depends(get_flow_service),
):
    """Curva de alocacao de blocos de um IP na janela (modal do ranking).

    Mesmo filtro do ranking (sem protocolo/estado): conta todos os blocos do IP.
    """
    try:
        query = FlowQuery(
            data=data,
            data_fim=data_fim,
            ip=ip,
            hora_de=hora_de,
            hora_ate=hora_ate,
        )
    except ValidationError as exc:
        return JSONResponse(
            {
                "erro": "Parametros invalidos",
                "detalhes": jsonable_encoder(exc.errors()),
            },
            status_code=422,
        )

    return _executar(lambda: service.serie_ip(query, ip))

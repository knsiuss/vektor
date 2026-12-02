"""Admin endpoints for managing and testing tenant external MCP servers."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db_session, get_principal, get_settings
from api.security import require_admin_role
from core.config.settings import Settings, deployment_secret
from modules.identity.principal import Principal
from modules.llm_gateway.ssrf import SSRFBlockedError, validate_custom_base_url
from modules.mcp_client.client import ExternalMCPClient, MCPClientError, MCPSSRFError
from modules.mcp_client.models import ExternalMCPServer
from modules.mcp_client.repository import ExternalMCPRepository

router = APIRouter(prefix="/api/v1/mcp/servers", tags=["mcp-servers"])


class ExternalMCPCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    base_url: str = Field(min_length=8, max_length=512)
    auth_header: str | None = Field(default=None, max_length=512)
    enabled: bool = True


class ExternalMCPOut(BaseModel):
    id: str
    name: str
    base_url: str
    has_auth_header: bool
    enabled: bool
    created_at: datetime


class ExternalMCPTestOut(BaseModel):
    ok: bool
    tools: list[str]


def _to_out(row: ExternalMCPServer) -> ExternalMCPOut:
    return ExternalMCPOut(
        id=row.id,
        name=row.name,
        base_url=row.base_url,
        has_auth_header=bool(row.auth_header_ciphertext),
        enabled=row.enabled,
        created_at=row.created_at,
    )


def _master_key(settings: Settings) -> str | None:
    return deployment_secret(settings)


@router.get("", response_model=list[ExternalMCPOut])
async def list_external_mcp_servers(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> list[ExternalMCPOut]:
    require_admin_role(principal, action="Listing external MCP servers")
    rows = await ExternalMCPRepository(session).list_servers(principal.tenant_id)
    return [_to_out(r) for r in rows]


@router.post("", response_model=ExternalMCPOut, status_code=status.HTTP_201_CREATED)
async def create_external_mcp_server(
    payload: ExternalMCPCreateIn,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ExternalMCPOut:
    require_admin_role(principal, action="Registering external MCP server")
    try:
        clean_url = await asyncio.to_thread(
            validate_custom_base_url,
            payload.base_url,
            allow_local=settings.gateway_allow_local_endpoints,
        )
    except SSRFBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    master_key = _master_key(settings)
    if payload.auth_header and not master_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Vault is not configured: set VEKTOR_KMS_MASTER_KEY.",
        )
    row = await ExternalMCPRepository(session, master_key=master_key).create_server(
        tenant_id=principal.tenant_id,
        name=payload.name,
        base_url=clean_url,
        auth_header=payload.auth_header,
        enabled=payload.enabled,
    )
    return _to_out(row)


@router.delete("/{server_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_external_mcp_server(
    server_id: str,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> Response:
    require_admin_role(principal, action="Deleting external MCP server")
    deleted = await ExternalMCPRepository(session).delete_server(principal.tenant_id, server_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP server not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{server_id}/test", response_model=ExternalMCPTestOut)
async def test_external_mcp_server(
    server_id: str,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ExternalMCPTestOut:
    require_admin_role(principal, action="Testing external MCP server")
    repo = ExternalMCPRepository(session, master_key=_master_key(settings))
    server = await repo.get_server(principal.tenant_id, server_id)
    if server is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP server not found.")

    try:
        auth_header = repo.decrypt_auth_header(server)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc

    http_client = getattr(request.app.state, "http_client", None)
    client = ExternalMCPClient(
        allow_local=settings.gateway_allow_local_endpoints,
        client=http_client if isinstance(http_client, httpx.AsyncClient) else None,
    )
    try:
        tools = await client.list_tools(server.base_url, auth_header=auth_header)
    except MCPSSRFError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except MCPClientError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    names = [str(t.get("name")) for t in tools if isinstance(t, dict) and t.get("name")]
    return ExternalMCPTestOut(ok=True, tools=names)

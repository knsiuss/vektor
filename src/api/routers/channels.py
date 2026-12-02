import asyncio
from typing import Annotated, cast

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, HttpUrl
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db_session, get_principal, get_settings
from api.security import require_admin_role
from core.config.settings import Settings
from modules.channels.models import ChannelConnector, ChannelSession
from modules.channels.repository import ChannelNotFoundError, ChannelRepository
from modules.channels.schemas import ChannelCreate, ChannelResponse
from modules.channels.security import (
    ChannelSecretUnavailableError,
    channel_master_key,
    decrypt_channel_config,
)
from modules.identity.principal import Principal
from modules.llm_gateway.ssrf import SSRFBlockedError, validate_custom_base_url

router = APIRouter(prefix="/api/v1/channels", tags=["channels"])


class TelegramSetupIn(BaseModel):
    public_base_url: HttpUrl


def _webhook_path(connector: ChannelConnector) -> str:
    route_type = (
        "whatsapp"
        if connector.channel_type.startswith("whatsapp")
        else connector.channel_type
    )
    return f"/api/v1/public/channels/{route_type}/{connector.id}/webhook"


def _to_response(connector: ChannelConnector) -> ChannelResponse:
    return ChannelResponse(
        id=connector.id,
        tenant_id=connector.tenant_id,
        channel_type=connector.channel_type,
        name=connector.name,
        webhook_path=_webhook_path(connector),
        has_credentials=bool(connector.config),
        system_prompt=connector.system_prompt,
        auto_handover_threshold=connector.auto_handover_threshold,
        knowledge_scope=connector.knowledge_scope,
        is_active=connector.is_active,
        created_at=connector.created_at,
    )


@router.post("", response_model=ChannelResponse, status_code=status.HTTP_201_CREATED)
async def create_channel(
    payload: ChannelCreate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ChannelResponse:
    require_admin_role(principal, action="Managing channels")
    bridge_url = (payload.config.get("bridge_url") or "").strip()
    if payload.channel_type == "whatsapp_qr" and bridge_url:
        try:
            await asyncio.to_thread(
                validate_custom_base_url,
                bridge_url,
                allow_local=settings.gateway_allow_local_endpoints,
            )
        except SSRFBlockedError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Bridge URL is not allowed: {exc}",
            ) from exc
    try:
        connector = await ChannelRepository(session).create(
            principal.tenant_id,
            payload,
            master_key=channel_master_key(settings),
        )
    except ChannelSecretUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    return _to_response(connector)


@router.get("", response_model=list[ChannelResponse])
async def list_channels(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> list[ChannelResponse]:
    connectors = await ChannelRepository(session).list_for_tenant(principal.tenant_id)
    return [_to_response(c) for c in connectors]


class ChannelTypeMetrics(BaseModel):
    channel_type: str
    total_connectors: int
    total_sessions: int
    active_handovers: int
    ai_deflection_rate: float


class ChannelAnalyticsOut(BaseModel):
    total_connectors: int
    total_sessions: int
    active_handovers: int
    ai_deflection_rate: float
    by_channel: list[ChannelTypeMetrics]


def compute_deflection_rate(total_sessions: int, active_handovers: int) -> float:
    """Percentage of sessions handled by AI without human handover (0.0 - 1.0)."""
    if total_sessions <= 0:
        return 1.0
    handled_by_ai = max(0, total_sessions - active_handovers)
    return round(handled_by_ai / total_sessions, 4)


@router.get("/analytics", response_model=ChannelAnalyticsOut)
async def get_channel_analytics(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> ChannelAnalyticsOut:
    """Aggregate connector and session counts directly in SQL using GROUP BY."""
    conn_stmt = (
        select(ChannelConnector.channel_type, func.count(ChannelConnector.id))
        .where(ChannelConnector.tenant_id == principal.tenant_id)
        .group_by(ChannelConnector.channel_type)
    )
    conn_rows = (await session.execute(conn_stmt)).all()

    sess_stmt = (
        select(
            ChannelConnector.channel_type,
            func.count(ChannelSession.id),
            func.coalesce(
                func.sum(case((ChannelSession.handover_mode.is_(True), 1), else_=0)),
                0,
            ),
        )
        .join(ChannelConnector, ChannelSession.connector_id == ChannelConnector.id)
        .where(ChannelSession.tenant_id == principal.tenant_id)
        .group_by(ChannelConnector.channel_type)
    )
    sess_rows = (await session.execute(sess_stmt)).all()

    grouped: dict[str, dict[str, int]] = {}
    for ctype, count in conn_rows:
        grouped[str(ctype)] = {"connectors": int(count), "sessions": 0, "handovers": 0}
    for ctype, total_s, handovers in sess_rows:
        bucket = grouped.setdefault(
            str(ctype), {"connectors": 0, "sessions": 0, "handovers": 0}
        )
        bucket["sessions"] = int(total_s)
        bucket["handovers"] = int(handovers)

    by_channel = [
        ChannelTypeMetrics(
            channel_type=ctype,
            total_connectors=counts["connectors"],
            total_sessions=counts["sessions"],
            active_handovers=counts["handovers"],
            ai_deflection_rate=compute_deflection_rate(counts["sessions"], counts["handovers"]),
        )
        for ctype, counts in sorted(grouped.items())
    ]

    total_connectors = sum(c.total_connectors for c in by_channel)
    total_sessions = sum(c.total_sessions for c in by_channel)
    active_handovers = sum(c.active_handovers for c in by_channel)
    return ChannelAnalyticsOut(
        total_connectors=total_connectors,
        total_sessions=total_sessions,
        active_handovers=active_handovers,
        ai_deflection_rate=compute_deflection_rate(total_sessions, active_handovers),
        by_channel=by_channel,
    )


@router.post("/{connector_id}/telegram/setup")
async def setup_telegram_webhook(
    connector_id: str,
    payload: TelegramSetupIn,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    """One-click Telegram Bot API setWebhook registration with secret_token."""
    require_admin_role(principal, action="Configuring Telegram webhooks")
    try:
        await asyncio.to_thread(
            validate_custom_base_url,
            str(payload.public_base_url),
            allow_local=settings.gateway_allow_local_endpoints,
        )
    except SSRFBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Public base URL is not allowed: {exc}",
        ) from exc
    try:
        connector = await ChannelRepository(session).get_for_tenant(
            connector_id, principal.tenant_id
        )
    except ChannelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    if connector.channel_type != "telegram":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Not a Telegram bot.")

    cfg = decrypt_channel_config(
        connector.config,
        master_key=channel_master_key(settings),
        tenant_id=connector.tenant_id,
        connector_id=connector.id,
    )
    bot_token = cfg.get("bot_token", "")
    if not bot_token:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing bot_token.")

    webhook_url = f"{str(payload.public_base_url).rstrip('/')}{_webhook_path(connector)}"
    client = cast(httpx.AsyncClient, request.app.state.http_client)
    res = await client.post(
        f"https://api.telegram.org/bot{bot_token}/setWebhook",
        json={"url": webhook_url, "secret_token": connector.webhook_secret},
        timeout=15.0,
    )
    if res.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telegram setWebhook call failed.",
        )
    return {"status": "configured", "webhook_url": webhook_url}


@router.delete("/{connector_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_channel(
    connector_id: str,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> None:
    require_admin_role(principal, action="Deleting channels")
    try:
        await ChannelRepository(session).delete(connector_id, principal.tenant_id)
    except ChannelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

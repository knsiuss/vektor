import json
from collections.abc import Awaitable, Callable
from secrets import compare_digest
from typing import Annotated, Any, cast

import httpx
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import (
    ChatServiceFactory,
    get_chat_service_factory,
    get_db_session,
    get_session_factory,
    get_settings,
)
from core.config.settings import Settings
from modules.ai_runtime.pii import PIIScrubber
from modules.ai_runtime.schemas import ChatTurnInput
from modules.channels.adapters import (
    deliver_channel_reply,
    parse_discord_interaction,
    parse_telegram_update,
    parse_whatsapp_webhook,
)
from modules.channels.dedup import WebhookDeduplicator
from modules.channels.models import ChannelConnector
from modules.channels.repository import ChannelNotFoundError, ChannelRepository, channel_owner_id
from modules.channels.security import (
    ChannelSecretUnavailableError,
    channel_master_key,
    decrypt_channel_config,
    verify_discord_signature,
    verify_meta_signature,
)
from modules.conversations.models import ConversationMessage
from modules.identity.principal import Principal
from modules.usage.budget import BudgetExceededError, BudgetRepository
from modules.usage.recorder import UsageRecorder

router = APIRouter(prefix="/api/v1/public/channels", tags=["channel-webhooks"])
_dedup = WebhookDeduplicator()
_pii_scrubber = PIIScrubber()


def _connector_loader(
    expected_types: frozenset[str],
) -> Callable[[str, Request, AsyncSession], Awaitable[ChannelConnector]]:
    """Build a per-protocol connector loader so route confusion cannot skip auth."""

    async def _load(
        connector_id: str,
        request: Request,
        session: Annotated[AsyncSession, Depends(get_db_session)],
    ) -> ChannelConnector:
        try:
            connector = await ChannelRepository(session).get_active(connector_id)
        except ChannelNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

        if connector.channel_type not in expected_types:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Channel connector not found for this protocol.",
            )

        presented = (
            request.headers.get("x-telegram-bot-api-secret-token")
            or request.query_params.get("secret")
            or ""
        )
        secret_ok = bool(connector.webhook_secret) and bool(presented)
        if connector.channel_type != "discord" and not (
            secret_ok and compare_digest(presented, connector.webhook_secret)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Invalid webhook secret."
            )

        principal = Principal(
            user_id=channel_owner_id(connector.channel_type, "webhook"),
            tenant_id=connector.tenant_id,
            roles=frozenset({"member"}),
        )
        request.state.principal = principal
        request.state.usage_recorder = UsageRecorder(get_session_factory(request), principal)
        return connector

    return _load


_load_telegram_connector = _connector_loader(frozenset({"telegram"}))
_load_whatsapp_connector = _connector_loader(frozenset({"whatsapp_cloud", "whatsapp_qr"}))
_load_discord_connector = _connector_loader(frozenset({"discord"}))


def _channel_config(connector: ChannelConnector, settings: Settings) -> dict[str, str]:
    """Open this connector's credentials, or fail with a clear 503 instead of a 500."""
    try:
        return decrypt_channel_config(
            connector.config,
            master_key=channel_master_key(settings),
            tenant_id=connector.tenant_id,
            connector_id=connector.id,
        )
    except ChannelSecretUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc


async def _run_turn_if_not_handed_over(
    session: AsyncSession,
    connector: ChannelConnector,
    external_user_id: str,
    text: str,
    service_factory: ChatServiceFactory,
    *,
    request: Request,
) -> str | None:
    principal = Principal(
        user_id=channel_owner_id(connector.channel_type, external_user_id),
        tenant_id=connector.tenant_id,
        roles=frozenset({"member"}),
    )
    # The conversation is owned by the sender, not by the webhook identity that auth
    # installed, so the turn must run as the sender.
    request.state.acting_principal = principal
    channel_session = await ChannelRepository(session).get_or_create_session(
        connector, external_user_id
    )
    if channel_session.handover_mode:
        session.add(
            ConversationMessage(
                conversation_id=channel_session.conversation_id,
                role="user",
                content=text,
            )
        )
        await session.flush()
        return None
    try:
        await BudgetRepository(session, principal).ensure_within_budget()
    except BudgetExceededError:
        return "Maaf, kuota layanan sedang penuh. Silakan coba lagi nanti."

    sanitized_text = _pii_scrubber.redact(text).sanitized
    if connector.system_prompt:
        request.state.system_prompt_override = connector.system_prompt
    turn_input = ChatTurnInput(
        message=sanitized_text,
        conversation_id=channel_session.conversation_id,
        document_ids=connector.knowledge_scope,
        enable_tools=False,
        allow_mutating_tools=False,
    )
    result = await service_factory(session).execute_turn(turn_input)
    if result.status == "unknown":
        channel_session.unknown_streak += 1
        if (
            connector.auto_handover_threshold > 0
            and channel_session.unknown_streak >= connector.auto_handover_threshold
        ):
            channel_session.handover_mode = True
    else:
        channel_session.unknown_streak = 0
    await session.flush()
    return result.reply


async def _process_channel_bg(
    request: Request,
    connector: ChannelConnector,
    cfg: dict[str, str],
    external_user_id: str,
    reply_target_id: str,
    text: str,
    service_factory: ChatServiceFactory,
    *,
    allow_local: bool,
) -> None:
    try:
        async with get_session_factory(request)() as bg_session:
            reply = await _run_turn_if_not_handed_over(
                bg_session, connector, external_user_id, text, service_factory, request=request
            )
            await bg_session.commit()
    finally:
        recorder = getattr(request.state, "usage_recorder", None)
        if isinstance(recorder, UsageRecorder):
            await recorder.flush()
    if not reply:
        return
    http_client = cast(httpx.AsyncClient, request.app.state.http_client)
    await deliver_channel_reply(
        client=http_client,
        channel_type=connector.channel_type,
        config=cfg,
        recipient=reply_target_id,
        text=reply,
        allow_local=allow_local,
    )


@router.post("/telegram/{connector_id}/webhook")
async def telegram_webhook(
    payload: dict[str, Any],
    request: Request,
    background_tasks: BackgroundTasks,
    connector: Annotated[ChannelConnector, Depends(_load_telegram_connector)],
    settings: Annotated[Settings, Depends(get_settings)],
    service_factory: Annotated[ChatServiceFactory, Depends(get_chat_service_factory)],
) -> dict[str, bool]:
    inbound = parse_telegram_update(payload)
    dedup = getattr(request.app.state, "webhook_dedup", _dedup)
    if inbound is None or not dedup.mark_if_new(connector.id, inbound.external_event_id):
        return {"ok": True}
    cfg = _channel_config(connector, settings)
    background_tasks.add_task(
        _process_channel_bg,
        request,
        connector,
        cfg,
        inbound.external_user_id,
        inbound.reply_target_id,
        inbound.text,
        service_factory,
        allow_local=settings.gateway_allow_local_endpoints,
    )
    return {"ok": True}


@router.get("/whatsapp/{connector_id}/webhook")
async def whatsapp_verify(
    connector_id: str,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    hub_mode: str = Query("", alias="hub.mode"),
    hub_verify_token: str = Query("", alias="hub.verify_token"),
    hub_challenge: str = Query("", alias="hub.challenge"),
) -> Response:
    try:
        connector = await ChannelRepository(session).get_active(connector_id)
    except ChannelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if not connector.channel_type.startswith("whatsapp"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="WhatsApp connector not found."
        )
    expected = str(connector.config.get("verify_token") or connector.webhook_secret or "").strip()
    if (
        hub_mode == "subscribe"
        and expected
        and hub_verify_token
        and compare_digest(hub_verify_token, expected)
    ):
        return Response(content=hub_challenge, media_type="text/plain")
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Verification failed.")


@router.post("/whatsapp/{connector_id}/webhook")
async def whatsapp_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    connector: Annotated[ChannelConnector, Depends(_load_whatsapp_connector)],
    settings: Annotated[Settings, Depends(get_settings)],
    service_factory: Annotated[ChatServiceFactory, Depends(get_chat_service_factory)],
) -> dict[str, bool]:
    raw_body = await request.body()
    cfg = _channel_config(connector, settings)
    app_secret = cfg.get("app_secret", "")
    if not app_secret or not verify_meta_signature(
        raw_body, request.headers.get("x-hub-signature-256"), app_secret
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid Meta signature.")

    inbound = parse_whatsapp_webhook(cast(dict[str, Any], json.loads(raw_body)))
    dedup = getattr(request.app.state, "webhook_dedup", _dedup)
    if inbound is None or not dedup.mark_if_new(connector.id, inbound.external_event_id):
        return {"ok": True}
    background_tasks.add_task(
        _process_channel_bg,
        request,
        connector,
        cfg,
        inbound.external_user_id,
        inbound.reply_target_id,
        inbound.text,
        service_factory,
        allow_local=settings.gateway_allow_local_endpoints,
    )
    return {"ok": True}


@router.post("/discord/{connector_id}/webhook")
async def discord_webhook(
    request: Request,
    connector: Annotated[ChannelConnector, Depends(_load_discord_connector)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    service_factory: Annotated[ChatServiceFactory, Depends(get_chat_service_factory)],
) -> dict[str, Any]:
    raw_body = await request.body()
    cfg = _channel_config(connector, settings)
    public_key = cfg.get("public_key", "")
    if not public_key or not verify_discord_signature(
        raw_body,
        request.headers.get("x-signature-ed25519"),
        request.headers.get("x-signature-timestamp"),
        public_key,
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Discord signature."
        )

    payload = cast(dict[str, Any], json.loads(raw_body))
    if payload.get("type") == 1:
        return {"type": 1}

    inbound = parse_discord_interaction(payload)
    dedup = getattr(request.app.state, "webhook_dedup", _dedup)
    if inbound is None or not dedup.mark_if_new(connector.id, inbound.external_event_id):
        return {"type": 4, "data": {"content": "Silakan kirim pesan teks."}}

    reply = await _run_turn_if_not_handed_over(
        session, connector, inbound.external_user_id, inbound.text, service_factory, request=request
    )
    if reply is None:
        return {"type": 4, "data": {"content": "Pesan Anda sedang ditangani oleh tim kami."}}
    return {"type": 4, "data": {"content": reply[:2000]}}

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, cast

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import (
    get_db_session,
    get_embedding_provider,
    get_principal,
    get_settings,
)
from api.security import require_admin_role
from core.config.settings import Settings
from core.netguard import BlockedAddressError
from modules.channels.adapters import deliver_channel_reply
from modules.channels.event_bus import inbox_event_bus
from modules.channels.repository import ChannelNotFoundError, ChannelRepository
from modules.channels.security import (
    ChannelSecretUnavailableError,
    channel_master_key,
    decrypt_channel_config,
)
from modules.conversations.models import ConversationMessage
from modules.identity.principal import Principal
from modules.knowledge.repository import DuplicateDocumentError, KnowledgeRepository
from modules.model_gateway.embeddings import EmbeddingProvider

router = APIRouter(prefix="/api/v1/inbox", tags=["inbox"])


class InboxSessionOut(BaseModel):
    id: str
    connector_id: str
    external_user_id: str
    conversation_id: str
    handover_mode: bool
    unknown_streak: int
    assigned_agent_id: str | None
    last_active_at: datetime


class HandoverToggleIn(BaseModel):
    handover_mode: bool


class InboxMessageOut(BaseModel):
    id: str
    role: str
    content: str
    provider: str | None
    created_at: datetime


class ManualReplyIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


@router.get("/sessions", response_model=list[InboxSessionOut])
async def list_inbox_sessions(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> list[InboxSessionOut]:
    require_admin_role(principal, action="Viewing tenant inbox sessions")
    rows = await ChannelRepository(session).list_sessions_for_tenant(principal.tenant_id)
    return [
        InboxSessionOut(
            id=r.id,
            connector_id=r.connector_id,
            external_user_id=r.external_user_id,
            conversation_id=r.conversation_id,
            handover_mode=r.handover_mode,
            unknown_streak=r.unknown_streak,
            assigned_agent_id=r.assigned_agent_id,
            last_active_at=r.last_active_at,
        )
        for r in rows
    ]


@router.patch("/sessions/{session_id}/handover", response_model=InboxSessionOut)
async def toggle_handover(
    session_id: str,
    payload: HandoverToggleIn,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> InboxSessionOut:
    """Switch a channel conversation between AI auto-reply and human handover."""
    require_admin_role(principal, action="Toggling inbox handover")
    try:
        row = await ChannelRepository(session).set_handover_mode(
            session_id, principal.tenant_id, payload.handover_mode
        )
    except ChannelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return InboxSessionOut(
        id=row.id,
        connector_id=row.connector_id,
        external_user_id=row.external_user_id,
        conversation_id=row.conversation_id,
        handover_mode=row.handover_mode,
        unknown_streak=row.unknown_streak,
        assigned_agent_id=row.assigned_agent_id,
        last_active_at=row.last_active_at,
    )


@router.get("/sessions/{session_id}/messages", response_model=list[InboxMessageOut])
async def list_session_messages(
    session_id: str,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> list[InboxMessageOut]:
    require_admin_role(principal, action="Reading inbox session messages")
    try:
        row = await ChannelRepository(session).get_session_for_tenant(
            session_id, principal.tenant_id
        )
    except ChannelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    stmt = (
        select(ConversationMessage)
        .where(ConversationMessage.conversation_id == row.conversation_id)
        .order_by(ConversationMessage.created_at.asc())
        .limit(200)
    )
    messages = list((await session.execute(stmt)).scalars().all())
    return [
        InboxMessageOut(
            id=m.id,
            role=m.role,
            content=m.content,
            provider=m.provider,
            created_at=m.created_at,
        )
        for m in messages
    ]


@router.post("/sessions/{session_id}/reply", response_model=InboxMessageOut)
async def send_manual_reply(
    session_id: str,
    payload: ManualReplyIn,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> InboxMessageOut:
    """Persist a human agent reply and deliver it to the external channel."""
    require_admin_role(principal, action="Sending manual inbox replies")
    repo = ChannelRepository(session)
    try:
        row = await repo.get_session_for_tenant(session_id, principal.tenant_id)
        connector = await repo.get_for_tenant(row.connector_id, principal.tenant_id)
    except ChannelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    msg = ConversationMessage(
        conversation_id=row.conversation_id,
        role="assistant",
        content=payload.message,
        provider="human",
        model="agent",
    )
    session.add(msg)
    await session.flush()
    await session.refresh(msg)
    await inbox_event_bus.publish(
        principal.tenant_id,
        "inbox.message",
        {"session_id": row.id, "role": "assistant"},
    )

    try:
        cfg = decrypt_channel_config(
            connector.config,
            master_key=channel_master_key(settings),
            tenant_id=connector.tenant_id,
            connector_id=connector.id,
        )
    except ChannelSecretUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    http_client = cast(httpx.AsyncClient, request.app.state.http_client)
    try:
        await deliver_channel_reply(
            client=http_client,
            channel_type=connector.channel_type,
            config=cfg,
            recipient=row.external_user_id,
            text=payload.message,
            allow_local=settings.gateway_allow_local_endpoints,
        )
    except (BlockedAddressError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return InboxMessageOut(
        id=msg.id,
        role=msg.role,
        content=msg.content,
        provider=msg.provider,
        created_at=msg.created_at,
    )


class AssignAgentIn(BaseModel):
    agent_id: str | None = None


class AssignAgentOut(BaseModel):
    session_id: str
    assigned_agent_id: str | None


class PromoteKBOut(BaseModel):
    document_id: str
    title: str
    status: str


@router.get("/stream")
async def stream_inbox_events(
    principal: Annotated[Principal, Depends(get_principal)],
) -> StreamingResponse:
    """Real-time SSE stream of incoming channel messages and handover updates."""
    require_admin_role(principal, action="Streaming tenant inbox events")

    async def _gen() -> AsyncIterator[str]:
        yield "event: inbox.connected\ndata: {}\n\n"
        async for frame in inbox_event_bus.subscribe(principal.tenant_id):
            yield frame

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )


@router.patch("/sessions/{session_id}/assign", response_model=AssignAgentOut)
async def assign_inbox_session(
    session_id: str,
    payload: AssignAgentIn,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> AssignAgentOut:
    """Assign (or unassign) a channel session to a human agent."""
    require_admin_role(principal, action="Assigning inbox sessions")
    target_agent = payload.agent_id if payload.agent_id is not None else principal.user_id
    try:
        row = await ChannelRepository(session).assign_agent(
            session_id, principal.tenant_id, target_agent
        )
    except ChannelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    await inbox_event_bus.publish(
        principal.tenant_id,
        "inbox.assigned",
        {"session_id": row.id, "assigned_agent_id": row.assigned_agent_id},
    )
    return AssignAgentOut(session_id=row.id, assigned_agent_id=row.assigned_agent_id)


@router.post(
    "/sessions/{session_id}/messages/{message_id}/promote-kb",
    response_model=PromoteKBOut,
    status_code=status.HTTP_201_CREATED,
)
async def promote_reply_to_kb(
    session_id: str,
    message_id: str,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
    embeddings: Annotated[EmbeddingProvider, Depends(get_embedding_provider)],
) -> PromoteKBOut:
    """Closed-loop learning: promote a human agent reply + user question into tenant KB."""
    require_admin_role(principal, action="Promoting inbox replies to tenant KB")
    try:
        ch_session = await ChannelRepository(session).get_session_for_tenant(
            session_id, principal.tenant_id
        )
    except ChannelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    stmt = (
        select(ConversationMessage)
        .where(ConversationMessage.conversation_id == ch_session.conversation_id)
        .order_by(ConversationMessage.created_at.asc())
    )
    messages = list((await session.execute(stmt)).scalars().all())
    target_idx = next((i for i, m in enumerate(messages) if m.id == message_id), None)
    if target_idx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found.")

    answer_msg = messages[target_idx]
    question_text = ""
    for prev in reversed(messages[:target_idx]):
        if prev.role == "user":
            question_text = prev.content
            break

    title = f"FAQ: {question_text[:80]}" if question_text else f"FAQ Inbox {message_id[:8]}"
    content = (
        f"Pertanyaan: {question_text}\nJawaban: {answer_msg.content}"
        if question_text
        else answer_msg.content
    )
    kb_repo = KnowledgeRepository(
        session=session,
        embedding_provider=embeddings,
        principal=principal,
    )
    try:
        doc = await kb_repo.ingest_document(
            title=title,
            content=content,
            source="inbox_handover",
            visibility="tenant",
        )
    except DuplicateDocumentError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="FAQ serupa sudah ada di Knowledge Base.",
        ) from exc

    return PromoteKBOut(document_id=doc.id, title=doc.title, status="indexed")

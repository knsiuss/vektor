from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import (
    ChatServiceFactory,
    get_chat_service,
    get_chat_service_factory,
    get_db_session,
    get_principal,
    get_selected_model,
    get_session_factory,
    get_settings,
    get_usage_recorder,
    require_budget,
)
from api.security import require_admin_role
from api.streaming import stream_events
from core.config.settings import Settings
from modules.ai_runtime.schemas import ChatTurnInput, ChatTurnResult
from modules.ai_runtime.service import ChatService
from modules.conversations.repository import ConversationNotFoundError, ConversationRepository
from modules.identity.principal import Principal
from modules.llm_gateway.policy import allowed_models, is_model_allowed
from modules.model_gateway.exceptions import (
    ModelGatewayError,
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from modules.settings.profile_models import ProviderProfile
from modules.usage.recorder import UsageRecorder
from modules.usage.repository import UsageEventRepository
from modules.usage.schemas import BudgetStatus, FeedbackInput, FeedbackResponse

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


def _guard_mutating_tools(payload: ChatTurnInput, principal: Principal) -> None:
    """Enabling mutating tools changes the host, so it is an operator decision.

    The flag arrives in the request body, so trusting it as-is would let any member run
    shell commands or write skill files.
    """
    if payload.allow_mutating_tools:
        require_admin_role(principal, action="Enabling mutating tools")


async def _resolve_effective_model(
    payload: ChatTurnInput,
    session: AsyncSession,
    principal: Principal,
    selected_model: str | None,
    settings: Settings,
) -> str | None:
    """Resolve the model that will actually be sent upstream, including profile defaults."""
    if payload.model:
        return payload.model
    if payload.provider_profile_id:
        stmt = select(ProviderProfile.model).where(
            ProviderProfile.id == payload.provider_profile_id,
            ProviderProfile.tenant_id == principal.tenant_id,
            ProviderProfile.user_id == principal.user_id,
        )
        profile_model = (await session.execute(stmt)).scalar_one_or_none()
        if profile_model:
            return profile_model
    else:
        stmt = (
            select(ProviderProfile.model)
            .where(
                ProviderProfile.tenant_id == principal.tenant_id,
                ProviderProfile.user_id == principal.user_id,
                ProviderProfile.is_default.is_(True),
            )
            .limit(1)
        )
        default_profile_model = (await session.execute(stmt)).scalar_one_or_none()
        if default_profile_model:
            return default_profile_model
    return selected_model or settings.llm_default_model


async def _enforce_model_policy(
    payload: ChatTurnInput,
    session: AsyncSession,
    principal: Principal,
    selected_model: str | None,
    settings: Settings,
) -> None:
    """Refuse any effective model outside the tenant allowlist before tokens are billed."""
    allowed = await allowed_models(session, principal.tenant_id)
    if not allowed:
        return
    effective = await _resolve_effective_model(
        payload, session, principal, selected_model, settings
    )
    if not is_model_allowed(effective, allowed):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The requested model is not allowed by tenant policy.",
        )


@router.post("", response_model=ChatTurnResult)
async def create_chat_turn(
    payload: ChatTurnInput,
    chat_service: Annotated[ChatService, Depends(get_chat_service)],
    budget: Annotated[BudgetStatus, Depends(require_budget)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    selected_model: Annotated[str | None, Depends(get_selected_model)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ChatTurnResult:
    """Execute a single or multi-turn conversational request."""
    del budget  # The dependency only exists to reject exhausted tenants.
    _guard_mutating_tools(payload, principal)
    await _enforce_model_policy(payload, session, principal, selected_model, settings)
    try:
        return await chat_service.execute_turn(payload)
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ProviderAuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LLM provider authentication is not properly configured.",
        ) from exc
    except ProviderRateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="LLM provider rate limit exceeded. Please retry later.",
        ) from exc
    except ProviderTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="LLM provider request timed out.",
        ) from exc
    except ProviderResponseError as exc:
        # A wrong model id is the caller's choice, not a provider outage.
        if exc.model and exc.status_code in (400, 404):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Upstream LLM provider failed to fulfill the request.",
        ) from exc
    except ModelGatewayError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Upstream LLM provider failed to fulfill the request.",
        ) from exc


@router.post("/stream")
async def stream_chat_turn(
    payload: ChatTurnInput,
    request: Request,
    service_factory: Annotated[ChatServiceFactory, Depends(get_chat_service_factory)],
    recorder: Annotated[UsageRecorder, Depends(get_usage_recorder)],
    budget: Annotated[BudgetStatus, Depends(require_budget)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    selected_model: Annotated[str | None, Depends(get_selected_model)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> StreamingResponse:
    """Stream conversational chunks over Server-Sent Events and persist the turn.

    The stream owns its database session: a request-scoped dependency session may already be
    closed by the time the response body is produced. If the reader disconnects (Stop), the
    answer text sent so far is saved with a "stopped" marker.
    """
    del budget
    _guard_mutating_tools(payload, principal)
    await _enforce_model_policy(payload, session, principal, selected_model, settings)

    async def _events() -> AsyncIterator[str]:
        async with get_session_factory(request)() as session:
            async for frame in stream_events(
                service=service_factory(session),
                session=session,
                payload=payload,
                recorder=recorder,
            ):
                yield frame

    return StreamingResponse(
        _events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )


@router.post("/feedback", response_model=FeedbackResponse, status_code=status.HTTP_201_CREATED)
async def submit_feedback(
    payload: FeedbackInput,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> FeedbackResponse:
    """Record a thumbs up/down on one of the caller's own assistant answers."""
    conversation = await ConversationRepository(
        session=session, principal=principal
    ).get_conversation(payload.conversation_id)
    if conversation is None or not any(
        message.id == payload.message_id for message in conversation.messages
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="That message is not part of a conversation you can read.",
        )

    return await UsageEventRepository(session=session, principal=principal).record_feedback(
        conversation_id=payload.conversation_id,
        message_id=payload.message_id,
        rating=payload.rating,
        comment=payload.comment,
    )

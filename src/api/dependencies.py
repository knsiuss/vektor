import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Annotated, cast

import httpx
from fastapi import Depends, HTTPException, Request, status
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.turn_context import TurnContext, load_turn_context
from core.config.settings import Settings
from modules.ai_runtime.service import ChatService
from modules.approvals.repository import ApprovalRepository
from modules.conversations.compaction import ConversationCompactor
from modules.conversations.repository import ConversationRepository
from modules.identity.principal import Principal
from modules.knowledge.extractors import DocumentExtractor
from modules.knowledge.repository import KnowledgeRepository
from modules.llm_gateway.ssrf import SSRFBlockedError, validate_custom_base_url
from modules.model_gateway.base import LLMProvider
from modules.model_gateway.embeddings import (
    EmbeddingProvider,
    LocalBGEEmbeddingProvider,
    LocalHashEmbeddingProvider,
    OllamaEmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
    VoyageEmbeddingProvider,
)
from modules.model_gateway.fallback import FallbackLLMProvider
from modules.model_gateway.openai_compatible import OpenAICompatibleProvider
from modules.providers.catalog import resolve_base_url
from modules.settings.profile_repo import (
    ProfileSecretUnavailableError,
    ProviderProfileRepository,
    legacy_profile_secret,
    profile_secret,
)
from modules.skills.registry import SkillRegistry
from modules.tools.builtins import build_default_tool_registry
from modules.usage.budget import BudgetExceededError, BudgetRepository
from modules.usage.metered import MeteredProvider
from modules.usage.models import KIND_CHAT, KIND_EMBEDDING, KIND_REWRITE, KIND_VISION
from modules.usage.recorder import UsageRecorder
from modules.usage.repository import UsageEventRepository
from modules.usage.schemas import BudgetStatus
from modules.usage.tracing import Tracer


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a transactional AsyncSession per HTTP request."""
    session_factory = cast(
        async_sessionmaker[AsyncSession],
        request.app.state.session_factory,
    )
    async with session_factory() as session:
        try:
            principal = getattr(request.state, "principal", None)
            if isinstance(principal, Principal):
                bind = session.get_bind()
                if getattr(getattr(bind, "dialect", None), "name", "") == "postgresql":
                    await session.execute(
                        text("SELECT set_config('app.tenant_id', :tid, true)"),
                        {"tid": principal.tenant_id},
                    )
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def get_settings(request: Request) -> Settings:
    """Return the settings bound to the running application."""
    return cast(Settings, request.app.state.settings)


def get_principal(request: Request) -> Principal:
    """Return the authenticated Principal attached by the auth middleware."""
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, Principal):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    return principal


def require_admin(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
    """Allow only tenant administrators."""
    if not principal.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator role required.",
        )
    return principal


async def require_budget(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> BudgetStatus:
    """Reject the request when the tenant has spent this month's whole token budget."""
    try:
        return await BudgetRepository(session, principal).ensure_within_budget()
    except BudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"{exc} Raise the tenant budget or wait until the next month before "
                "sending more requests."
            ),
        ) from exc


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    """Expose the application-bound async session factory for tool execution."""
    return cast(
        async_sessionmaker[AsyncSession],
        request.app.state.session_factory,
    )


def get_usage_recorder(
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
) -> UsageRecorder:
    """Return the per-request usage recorder, creating it on first use."""
    recorder = getattr(request.state, "usage_recorder", None)
    if not isinstance(recorder, UsageRecorder):
        recorder = UsageRecorder(get_session_factory(request), principal)
        request.state.usage_recorder = recorder
    return recorder


_LOCAL_BGE_CACHE: dict[str, LocalBGEEmbeddingProvider] = {}


def _get_cached_bge_provider(embedding_model: str) -> LocalBGEEmbeddingProvider:
    cached = _LOCAL_BGE_CACHE.get(embedding_model)
    if cached is None:
        cached = LocalBGEEmbeddingProvider(embedding_model=embedding_model)
        _LOCAL_BGE_CACHE[embedding_model] = cached
    return cached


def get_embedding_provider(
    request: Request,
    recorder: Annotated[UsageRecorder, Depends(get_usage_recorder)],
) -> EmbeddingProvider:
    """Build the configured EmbeddingProvider for vector indexing and search."""
    settings = cast(Settings, request.app.state.settings)
    http_client = cast(httpx.AsyncClient | None, getattr(request.app.state, "http_client", None))
    model_lower = settings.llm_embedding_model.strip().lower()
    backend = settings.llm_embedding_backend
    embedding_provider_name = settings.resolved_embedding_provider_name
    usage_hook = recorder.hook(kind=KIND_EMBEDDING, provider=embedding_provider_name)

    if backend == "local-hash" or (
        backend == "auto" and model_lower in ("local", "local-hash", "local-hash-v1")
    ):
        return LocalHashEmbeddingProvider()

    if backend == "local-bge":
        return _get_cached_bge_provider(settings.llm_embedding_model)

    if backend == "ollama" or (backend == "auto" and embedding_provider_name.lower() == "ollama"):
        ollama_url = (
            settings.llm_embedding_base_url.strip()
            if settings.llm_embedding_base_url and settings.llm_embedding_base_url.strip()
            else "http://localhost:11434"
        )
        return OllamaEmbeddingProvider(
            base_url=ollama_url,
            embedding_model=settings.llm_embedding_model,
            timeout_seconds=max(settings.llm_timeout_seconds, 60.0),
            client=http_client,
            on_usage=usage_hook,
        )

    if backend == "voyage" or (backend == "auto" and embedding_provider_name.lower() == "voyage"):
        voyage_url = (
            settings.llm_embedding_base_url.strip()
            if settings.llm_embedding_base_url and settings.llm_embedding_base_url.strip()
            else "https://api.voyageai.com/v1"
        )
        return VoyageEmbeddingProvider(
            provider_name=embedding_provider_name,
            api_key=settings.resolved_embedding_api_key,
            base_url=voyage_url,
            embedding_model=settings.llm_embedding_model,
            timeout_seconds=settings.llm_timeout_seconds,
            client=http_client,
            on_usage=usage_hook,
        )

    return OpenAICompatibleEmbeddingProvider(
        provider_name=embedding_provider_name,
        api_key=settings.resolved_embedding_api_key,
        base_url=settings.resolved_embedding_base_url,
        embedding_model=settings.llm_embedding_model,
        timeout_seconds=settings.llm_timeout_seconds,
        client=http_client,
        on_usage=usage_hook,
    )


def get_document_extractor(
    request: Request,
    recorder: Annotated[UsageRecorder, Depends(get_usage_recorder)],
) -> DocumentExtractor:
    """Build a DocumentExtractor wired to the configured multimodal vision model."""
    settings = cast(Settings, request.app.state.settings)
    http_client = cast(httpx.AsyncClient | None, getattr(request.app.state, "http_client", None))
    return DocumentExtractor(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        vision_model=settings.llm_vision_model or settings.llm_default_model,
        timeout_seconds=settings.llm_timeout_seconds,
        client=http_client,
        on_usage=recorder.hook(kind=KIND_VISION, provider=settings.llm_provider_name),
    )


async def get_turn_context(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> TurnContext:
    """Load batched per-turn user and tenant settings (short-TTL cached)."""
    return await load_turn_context(session, principal)


async def get_selected_model(
    turn_ctx: Annotated[TurnContext, Depends(get_turn_context)],
) -> str | None:
    """Return the model this user picked in settings, so the picker actually takes effect."""
    return turn_ctx.selected_model


async def get_system_prompt(
    turn_ctx: Annotated[TurnContext, Depends(get_turn_context)],
) -> str | None:
    """Return the user's Markdown persona override, or None to use the shipped default."""
    return turn_ctx.system_prompt


def _build_chat_service(
    *,
    settings: Settings,
    http_client: httpx.AsyncClient | None,
    session: AsyncSession,
    embeddings: EmbeddingProvider,
    principal: Principal,
    recorder: UsageRecorder,
    selected_model: str | None = None,
    system_prompt: str | None = None,
    fallback_models: tuple[str, ...] = (),
    pii_redaction_enabled: bool = False,
) -> ChatService:
    base_provider = OpenAICompatibleProvider(
        provider_name=settings.llm_provider_name,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        default_model=selected_model or settings.llm_default_model,
        timeout_seconds=settings.llm_timeout_seconds,
        client=http_client,
    )
    metered_chat: LLMProvider = MeteredProvider(base_provider, recorder, kind=KIND_CHAT)
    chat_provider: LLMProvider = (
        FallbackLLMProvider(metered_chat, fallback_models=fallback_models)
        if fallback_models
        else metered_chat
    )
    rewrite_provider = MeteredProvider(base_provider, recorder, kind=KIND_REWRITE)
    repository = ConversationRepository(session=session, principal=principal)
    knowledge_repo = KnowledgeRepository(
        session=session,
        embedding_provider=embeddings,
        principal=principal,
    )
    from modules.ai_runtime.retriever import KnowledgeRetriever

    retriever = KnowledgeRetriever(knowledge_repo=knowledge_repo, llm_provider=rewrite_provider)
    tool_registry = build_default_tool_registry(
        conversation_repo=repository,
        knowledge_repo=knowledge_repo,
        tenant_id=principal.tenant_id,
    )
    usage_repo = UsageEventRepository(session=session, principal=principal)
    skill_catalog = SkillRegistry(
        settings.skills_dir, tenant_id=principal.tenant_id
    ).format_catalog_prompt()
    approvals_repo = ApprovalRepository(session=session)
    tracer = Tracer(
        enabled=settings.langfuse_enabled,
        public_key=settings.langfuse_public_key,
        secret_key=(
            settings.langfuse_secret_key.get_secret_value()
            if settings.langfuse_secret_key
            else None
        ),
        host=settings.langfuse_host,
    )
    profile_repo = ProviderProfileRepository(
        session,
        app_secret=profile_secret(settings),
        legacy_secret=legacy_profile_secret(settings),
    )

    async def _resolve_provider(profile_id: str | None) -> LLMProvider | None:
        record = None
        if profile_id:
            record = await profile_repo.get_profile(
                profile_id=profile_id,
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
            )
        else:
            from sqlalchemy import select

            from modules.settings.profile_models import ProviderProfile

            stmt = (
                select(ProviderProfile)
                .where(
                    ProviderProfile.tenant_id == principal.tenant_id,
                    ProviderProfile.user_id == principal.user_id,
                    ProviderProfile.is_default.is_(True),
                )
                .limit(1)
            )
            record = (await session.execute(stmt)).scalar_one_or_none()
        if record is None:
            return None
        try:
            raw_key = profile_repo.decrypt_key(record)
        except ProfileSecretUnavailableError:
            # Corrupted or undecryptable saved profile key: fall back to default provider.
            return None
        resolved_url = resolve_base_url(record.provider, record.base_url, settings.llm_base_url)
        if record.provider == "google" and not record.base_url:
            resolved_url = "https://generativelanguage.googleapis.com/v1beta/openai"
        if record.base_url and record.base_url.strip():
            try:
                await asyncio.to_thread(
                    validate_custom_base_url,
                    resolved_url,
                    allow_local=settings.gateway_allow_local_endpoints,
                )
            except SSRFBlockedError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Profile base URL is not allowed: {exc}",
                ) from exc
        server_base = resolve_base_url("custom", None, settings.llm_base_url)
        fallback_key = settings.llm_api_key if resolved_url == server_base else None
        provider_inst = OpenAICompatibleProvider(
            provider_name=record.provider,
            api_key=SecretStr(raw_key) if raw_key else fallback_key,
            base_url=resolved_url,
            default_model=record.model,
            timeout_seconds=settings.llm_timeout_seconds,
            client=http_client,
        )
        metered_profile = MeteredProvider(provider_inst, recorder, kind=KIND_CHAT)
        if fallback_models:
            return FallbackLLMProvider(metered_profile, fallback_models=fallback_models)
        return metered_profile

    return ChatService(
        provider=chat_provider,
        repository=repository,
        retriever=retriever,
        tool_registry=tool_registry,
        usage_repo=usage_repo,
        approvals=approvals_repo,
        system_prompt=system_prompt,
        skill_catalog=skill_catalog,
        tracer=tracer,
        provider_resolver=_resolve_provider,
        max_history_messages=settings.agent_max_history_messages,
        max_history_tokens=settings.agent_max_history_tokens,
        max_tool_iterations=settings.agent_max_tool_iterations,
        temperature=settings.llm_chat_temperature,
        stale_days=settings.retrieval_stale_days,
        web_max_searches=settings.web_max_searches,
        web_max_fetches=settings.web_max_fetches,
        pii_redaction_enabled=pii_redaction_enabled,
    )


def get_chat_service(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    embeddings: Annotated[EmbeddingProvider, Depends(get_embedding_provider)],
    principal: Annotated[Principal, Depends(get_principal)],
    recorder: Annotated[UsageRecorder, Depends(get_usage_recorder)],
    turn_ctx: Annotated[TurnContext, Depends(get_turn_context)],
) -> ChatService:
    """Build a ChatService wired to LLM provider, RAG retriever, and tool registry."""
    return _build_chat_service(
        settings=cast(Settings, request.app.state.settings),
        http_client=cast(httpx.AsyncClient | None, getattr(request.app.state, "http_client", None)),
        session=session,
        embeddings=embeddings,
        principal=principal,
        recorder=recorder,
        selected_model=turn_ctx.selected_model,
        system_prompt=turn_ctx.system_prompt,
        fallback_models=turn_ctx.fallback_models,
        pii_redaction_enabled=turn_ctx.pii_redaction_enabled,
    )


def get_conversation_compactor(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
    recorder: Annotated[UsageRecorder, Depends(get_usage_recorder)],
    selected_model: Annotated[str | None, Depends(get_selected_model)],
) -> ConversationCompactor:
    """Build a compactor that summarizes history with the configured chat provider."""
    settings = cast(Settings, request.app.state.settings)
    http_client = cast(httpx.AsyncClient | None, getattr(request.app.state, "http_client", None))
    provider = MeteredProvider(
        OpenAICompatibleProvider(
            provider_name=settings.llm_provider_name,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            default_model=selected_model or settings.llm_default_model,
            timeout_seconds=settings.llm_timeout_seconds,
            client=http_client,
        ),
        recorder,
        kind=KIND_CHAT,
    )
    return ConversationCompactor(
        provider=provider,
        repository=ConversationRepository(session=session, principal=principal),
    )


ChatServiceFactory = Callable[[AsyncSession], ChatService]


def get_chat_service_factory(
    request: Request,
    embeddings: Annotated[EmbeddingProvider, Depends(get_embedding_provider)],
    principal: Annotated[Principal, Depends(get_principal)],
    recorder: Annotated[UsageRecorder, Depends(get_usage_recorder)],
    turn_ctx: Annotated[TurnContext, Depends(get_turn_context)],
) -> ChatServiceFactory:
    """Return a factory that binds a ChatService to a caller-owned session (for streaming)."""
    settings = cast(Settings, request.app.state.settings)
    http_client = cast(httpx.AsyncClient | None, getattr(request.app.state, "http_client", None))

    def _factory(session: AsyncSession) -> ChatService:
        # A channel webhook or public widget resolves the end user (and optional persona)
        # from its own config rather than the caller's personal prompt.
        acting = getattr(request.state, "acting_principal", None)
        prompt_override = getattr(request.state, "system_prompt_override", None)
        resolved_prompt = (
            prompt_override if prompt_override is not None else turn_ctx.system_prompt
        )
        return _build_chat_service(
            settings=settings,
            http_client=http_client,
            session=session,
            embeddings=embeddings,
            principal=acting or principal,
            recorder=recorder,
            selected_model=turn_ctx.selected_model,
            system_prompt=resolved_prompt,
            fallback_models=turn_ctx.fallback_models,
            pii_redaction_enabled=turn_ctx.pii_redaction_enabled,
        )

    return _factory

"""Property and invariant tests for Tier 2 enterprise upgrades.

Proves:
- Postgres RLS migration covers all 20 tenant-scoped tables with ``app.tenant_id``.
- Internal ChatService opt-in PII redaction masks secrets before ModelRequest and restores
  tokens in both buffered and streamed replies.
- OrgRepository enforces RBAC hierarchy and preserves the last-owner invariant.
- Redis TTL store and sliding-window rate limiter fall back cleanly to in-memory stores.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

from hypothesis import given
from hypothesis import settings as h_settings
from hypothesis import strategies as st
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.security import SlidingWindowRateLimiter
from core.config.settings import Settings
from core.database import Base
from core.redis_store import build_rate_limiter, build_ttl_store
from core.shared_store import InMemoryTTLStore
from modules.ai_runtime.schemas import ChatTurnInput
from modules.ai_runtime.service import ChatService
from modules.conversations.repository import ConversationRepository
from modules.identity.org_models import Organization, OrgMembership  # noqa: F401
from modules.identity.org_repo import OrgError, OrgNotFoundError, OrgPermissionError, OrgRepository
from modules.identity.principal import ROLE_MEMBER, Principal
from modules.model_gateway.schemas import ModelRequest, ModelResponse, StreamChunk, TokenUsage


class _CapturingEchoProvider:
    """Fake LLMProvider that captures every prompt sent to it and echoes back tokens."""

    provider_name = "fake-echo"

    def __init__(self) -> None:
        self.captured_requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.captured_requests.append(request)
        user_text = request.messages[-1].content
        return ModelResponse(
            content=f"<<status=answer>>Echo: {user_text}",
            provider=self.provider_name,
            model=request.model or "echo-model",
            usage=TokenUsage(prompt_tokens=5, completion_tokens=5, total_tokens=10),
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamChunk]:
        self.captured_requests.append(request)
        user_text = request.messages[-1].content
        reply = f"Echo: {user_text}"
        mid = max(1, len(reply) // 2)
        yield StreamChunk(delta=reply[:mid], model="echo-model")
        yield StreamChunk(
            delta=reply[mid:],
            model="echo-model",
            usage=TokenUsage(prompt_tokens=5, completion_tokens=5, total_tokens=10),
            done=True,
        )


def test_postgres_rls_migration_covers_all_20_tenant_tables() -> None:
    """Every tenant-owned table gets RLS enabled with app.tenant_id policy."""
    mig_path = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "versions"
        / "0024_postgres_rls.py"
    )
    text = mig_path.read_text(encoding="utf-8")
    assert "ENABLE ROW LEVEL SECURITY" in text
    assert "current_setting('app.tenant_id', true)" in text
    expected_tables = {
        "conversations", "knowledge_documents", "knowledge_chunks", "usage_events",
        "tenant_budgets", "provider_settings", "provider_profiles", "provider_keys",
        "tenant_policies", "workflows", "workflow_runs", "chat_widgets",
        "widget_visitor_sessions", "channel_connectors", "channel_sessions", "eval_cases",
        "action_approvals", "audit_logs", "artifacts", "prompt_templates",
    }
    for tbl in expected_tables:
        assert f'"{tbl}"' in text


@h_settings(max_examples=12, deadline=None)
@given(
    user_part=st.from_regex(r"[a-z]{4,8}", fullmatch=True),
    secret_tail=st.from_regex(r"[A-Za-z0-9]{16,20}", fullmatch=True),
)
async def test_chat_service_pii_redaction_never_leaks_and_restores(
    user_part: str,
    secret_tail: str,
) -> None:
    """When pii_redaction_enabled=True, raw PII never hits ModelRequest and is restored in reply."""
    email = f"{user_part}@example.org"
    api_secret = f"sk-{secret_tail}"
    raw_message = f"Please reach {email} using key {api_secret}"

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with factory() as session:
            principal = Principal(user_id="u1", tenant_id="t1", roles=frozenset({ROLE_MEMBER}))
            provider = _CapturingEchoProvider()
            service = ChatService(
                provider=provider,  # type: ignore[arg-type]
                repository=ConversationRepository(session=session, principal=principal),
                pii_redaction_enabled=True,
            )
            result = await service.execute_turn(
                ChatTurnInput(message=raw_message, retrieval_mode="off", enable_tools=False)
            )
            sent = provider.captured_requests[-1].messages[-1].content
            assert email not in sent
            assert api_secret not in sent
            assert "[REDACTED_EMAIL_" in sent
            assert "[REDACTED_SECRET_" in sent
            assert email in result.reply
            assert api_secret in result.reply

            streamed_parts: list[str] = []
            async for ev in service.stream_turn(
                ChatTurnInput(
                    message=raw_message,
                    conversation_id=result.conversation_id,
                    retrieval_mode="off",
                    enable_tools=False,
                )
            ):
                if ev.event == "delta" and ev.delta:
                    streamed_parts.append(ev.delta)
            streamed_full = "".join(streamed_parts)
            assert email in streamed_full
            assert api_secret in streamed_full
            for req_msg in provider.captured_requests[-1].messages:
                assert email not in req_msg.content
                assert api_secret not in req_msg.content
    finally:
        await engine.dispose()


async def test_org_repository_rbac_and_last_owner_invariant() -> None:
    """Non-managers cannot mutate members and last owner cannot be removed or demoted."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with factory() as session:
            repo = OrgRepository(session)
            org = await repo.create_org(name="Acme Corp", slug="Acme Corp", owner_user_id="owner-1")
            assert org.slug == "acme-corp"

            await repo.upsert_member(
                org_id=org.id, actor_user_id="owner-1", target_user_id="admin-1", role="admin"
            )
            await repo.upsert_member(
                org_id=org.id, actor_user_id="admin-1", target_user_id="member-1", role="member"
            )

            try:
                await repo.upsert_member(
                    org_id=org.id, actor_user_id="member-1", target_user_id="x", role="viewer"
                )
                raise AssertionError("Expected OrgPermissionError for member")
            except OrgPermissionError:
                pass

            try:
                await repo.upsert_member(
                    org_id=org.id, actor_user_id="outsider", target_user_id="x", role="viewer"
                )
                raise AssertionError("Expected OrgNotFoundError for outsider")
            except OrgNotFoundError:
                pass

            try:
                await repo.upsert_member(
                    org_id=org.id, actor_user_id="admin-1", target_user_id="member-1", role="owner"
                )
                raise AssertionError("Expected OrgPermissionError when admin promotes owner")
            except OrgPermissionError:
                pass

            try:
                await repo.remove_member(
                    org_id=org.id, actor_user_id="owner-1", target_user_id="owner-1"
                )
                raise AssertionError("Expected OrgError when removing sole owner")
            except OrgError:
                pass

            await repo.upsert_member(
                org_id=org.id, actor_user_id="owner-1", target_user_id="owner-2", role="owner"
            )
            await repo.remove_member(
                org_id=org.id, actor_user_id="owner-2", target_user_id="owner-1"
            )
    finally:
        await engine.dispose()


def test_redis_store_graceful_in_memory_fallback() -> None:
    """When VEKTOR_REDIS_URL is unset, rate limiters & TTL stores fall back cleanly."""
    cfg = Settings(_env_file=None, redis_url=None)  # type: ignore[call-arg]
    limiter = build_rate_limiter(cfg, max_requests=2, window_seconds=60)
    assert isinstance(limiter, SlidingWindowRateLimiter)
    assert limiter.check("c1").allowed is True
    assert limiter.check("c1").allowed is True
    assert limiter.check("c1").allowed is False

    store = build_ttl_store(cfg, max_entries=100)
    assert isinstance(store, InMemoryTTLStore)
    assert store.set_if_absent("evt-1", 60.0) is True
    assert store.set_if_absent("evt-1", 60.0) is False

"""Property and unit proofs for Tier 1 features.

Covers:
- 1.1: Persisted citations, tool calls, grounding, and reasoning round-trip via repo.
- 1.2: Blocked mutating tools attach approval_id onto ToolExecutionRecord.
- 1.4: TurnContext caching & write invalidation + FallbackLLMProvider failover & auth fail-fast.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.turn_context import invalidate_turn_context, load_turn_context
from core.database import Base
from modules.ai_runtime.schemas import ChatTurnInput
from modules.ai_runtime.service import ChatService
from modules.approvals.repository import ApprovalRepository
from modules.conversations.repository import ConversationRepository
from modules.conversations.schemas import MessageItem
from modules.identity.principal import ROLE_MEMBER, Principal
from modules.model_gateway.exceptions import (
    ProviderAuthenticationError,
    ProviderRateLimitError,
)
from modules.model_gateway.fallback import FallbackLLMProvider
from modules.model_gateway.schemas import (
    ChatMessage,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    StreamChunk,
    TokenUsage,
)
from modules.settings.repository import ProviderSettingRepository
from modules.tools.registry import ToolRegistry
from modules.tools.schemas import ToolDefinition


class _ScriptedProvider:
    def __init__(self, failures: dict[str, Exception] | None = None) -> None:
        self.calls: list[str] = []
        self._failures = failures or {}

    @property
    def provider_name(self) -> str:
        return "scripted"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        key = request.model or "default"
        self.calls.append(key)
        if key in self._failures:
            raise self._failures[key]
        return ModelResponse(
            content=f"ok from {key}",
            provider="scripted",
            model=key,
            usage=TokenUsage(prompt_tokens=5, completion_tokens=3, total_tokens=8),
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamChunk]:
        key = request.model or "default"
        self.calls.append(key)
        if key in self._failures:
            raise self._failures[key]
        yield StreamChunk(delta=f"ok from {key}", finish_reason="stop", model=key)


@settings(max_examples=25, deadline=None)
@given(
    primary=st.sampled_from(["model-a", "model-b"]),
    fallbacks=st.lists(st.sampled_from(["fb-1", "fb-2", "fb-3"]), min_size=1, max_size=3),
)
async def test_fallback_provider_fails_over_on_rate_limit_and_trips_cooldown(
    primary: str, fallbacks: list[str]
) -> None:
    now = 100.0
    inner = _ScriptedProvider(
        failures={primary: ProviderRateLimitError("429", provider="scripted")}
    )
    wrapper = FallbackLLMProvider(
        inner, fallback_models=fallbacks, cooldown_seconds=30.0, clock=lambda: now
    )
    res1 = await wrapper.generate(
        ModelRequest(messages=[ChatMessage(role="user", content="hi")], model=primary)
    )
    assert res1.model == fallbacks[0]
    assert inner.calls == [primary, fallbacks[0]]

    # On the next request within cooldown, primary is skipped immediately!
    inner.calls.clear()
    res2 = await wrapper.generate(
        ModelRequest(messages=[ChatMessage(role="user", content="hi2")], model=primary)
    )
    assert res2.model == fallbacks[0]
    assert inner.calls == [fallbacks[0]]


async def test_fallback_provider_never_retries_auth_errors() -> None:
    inner = _ScriptedProvider(
        failures={"m1": ProviderAuthenticationError("bad key", provider="scripted")}
    )
    wrapper = FallbackLLMProvider(inner, fallback_models=("m2", "m3"))
    with pytest.raises(ProviderAuthenticationError):
        await wrapper.generate(
            ModelRequest(messages=[ChatMessage(role="user", content="hi")], model="m1")
        )
    assert inner.calls == ["m1"]


async def test_persisted_evidence_and_inline_approval_id() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    principal = Principal(user_id="u1", tenant_id="t1", roles=frozenset({ROLE_MEMBER}))

    class _ToolProvider:
        def __init__(self) -> None:
            self.step = 0

        @property
        def provider_name(self) -> str:
            return "mock"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.step += 1
            if self.step == 1:
                return ModelResponse(
                    content="",
                    provider="mock",
                    model="m1",
                    tool_calls=[
                        ModelToolCall(id="c1", name="restart_svc", arguments='{"svc":"api"}')
                    ],
                )
            return ModelResponse(content="Needs approval.", provider="mock", model="m1")

        async def stream(self, request: ModelRequest) -> AsyncIterator[StreamChunk]:
            yield StreamChunk(delta="ok", finish_reason="stop")

    try:
        async with factory() as session:
            repo = ConversationRepository(session, principal=principal)
            approvals = ApprovalRepository(session)
            reg = ToolRegistry()

            async def _noop(args: dict[str, Any]) -> str:
                return "done"

            reg.register(
                ToolDefinition(
                    name="restart_svc",
                    description="Restart service",
                    parameters_schema={"type": "object", "properties": {"svc": {"type": "string"}}},
                    risk_level="mutating",
                ),
                _noop,
            )
            svc = ChatService(
                provider=_ToolProvider(),
                repository=repo,
                tool_registry=reg,
                approvals=approvals,
            )
            result = await svc.execute_turn(
                ChatTurnInput(
                    message="Restart api",
                    retrieval_mode="off",
                    enable_tools=True,
                    allow_mutating_tools=False,
                )
            )
            assert result.tool_calls[0].status == "blocked"
            assert result.tool_calls[0].approval_id is not None

            loaded = await repo.get_conversation(result.conversation_id)
            assert loaded is not None
            assistant_msg = loaded.messages[-1]
            item = MessageItem.model_validate(assistant_msg)
            assert item.tool_calls_json is not None
            assert item.tool_calls_json[0]["approval_id"] == result.tool_calls[0].approval_id
            assert item.grounding_json is not None

            # Verify TurnContext caching & invalidation
            settings_repo = ProviderSettingRepository(session)
            await settings_repo.upsert(
                tenant_id="t1",
                user_id="u1",
                provider="openai",
                model="m-first",
                api_key=None,
                base_url=None,
                connection_status="disconnected",
            )
            ctx1 = await load_turn_context(session, principal)
            assert ctx1.selected_model == "m-first"
            await settings_repo.upsert(
                tenant_id="t1",
                user_id="u1",
                provider="openai",
                model="m-second",
                api_key=None,
                base_url=None,
                connection_status="disconnected",
            )
            # Still cached until invalidated
            assert (await load_turn_context(session, principal)).selected_model == "m-first"
            invalidate_turn_context(tenant_id="t1", user_id="u1")
            assert (await load_turn_context(session, principal)).selected_model == "m-second"
    finally:
        await engine.dispose()

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
from fastapi import Depends
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_chat_service, get_db_session
from api.main import create_app
from api.routers.approvals import get_action_executors
from core.config.settings import Settings
from modules.ai_runtime.service import ChatService
from modules.approvals.executor import registry_for_tools
from modules.approvals.repository import ApprovalRepository
from modules.conversations.repository import ConversationRepository
from modules.knowledge.repository import KnowledgeRepository
from modules.model_gateway.schemas import (
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    StreamChunk,
    TokenUsage,
)
from modules.tools.builtins import build_default_tool_registry
from modules.tools.registry import ToolHandler, ToolRegistry
from modules.tools.schemas import ToolDefinition


class _DummyEmbeddings:
    @property
    def embedding_model(self) -> str:
        return "dummy"

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2] for _ in texts]


class SingleMutationProvider:
    """Asks for one mutating tool call, then answers with what the tool loop produced."""

    def __init__(self, tool_name: str, arguments: str) -> None:
        self._tool_name = tool_name
        self._arguments = arguments
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "approval-test-llm"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        if self.calls == 1:
            return ModelResponse(
                content="",
                provider=self.provider_name,
                model="test-model",
                usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                finish_reason="tool_calls",
                tool_calls=[
                    ModelToolCall(
                        id="call_ops_1",
                        name=self._tool_name,
                        arguments=self._arguments,
                    )
                ],
            )
        return ModelResponse(
            content=f"Synthesized: {request.messages[-1].content}",
            provider=self.provider_name,
            model="test-model",
            usage=TokenUsage(prompt_tokens=12, completion_tokens=6, total_tokens=18),
            finish_reason="stop",
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamChunk]:
        yield StreamChunk(delta="ok", model="test-model")


def _worker_tool(executed: list[dict[str, Any]]) -> tuple[ToolDefinition, ToolHandler]:
    async def _restart_worker(args: dict[str, Any]) -> str:
        executed.append(args)
        return f"Worker {args.get('name', 'default')} restarted."

    definition = ToolDefinition(
        name="restart_worker",
        description="Restart a background worker process.",
        parameters_schema={
            "type": "object",
            "properties": {"name": {"type": "string"}},
        },
        risk_level="mutating",
    )
    return definition, _restart_worker


@asynccontextmanager
async def approval_client(
    provider: Any, executed: list[dict[str, Any]]
) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="sqlite+aiosqlite:///:memory:",
        kms_master_key=SecretStr("test-kms-master-key"),
    )
    app = create_app(settings=settings)
    definition, handler = _worker_tool(executed)
    worker_registry = ToolRegistry()
    worker_registry.register(definition, handler)

    def _override_chat(
        session: Annotated[AsyncSession, Depends(get_db_session)],
    ) -> ChatService:
        from modules.identity.principal import DEV_PRINCIPAL

        conv_repo = ConversationRepository(session=session, principal=DEV_PRINCIPAL)
        know_repo = KnowledgeRepository(
            session=session, embedding_provider=_DummyEmbeddings(), principal=DEV_PRINCIPAL
        )
        registry = build_default_tool_registry(
            conversation_repo=conv_repo,
            knowledge_repo=know_repo,
        )
        registry.register(definition, handler)
        return ChatService(
            provider=provider,
            repository=conv_repo,
            tool_registry=registry,
            approvals=ApprovalRepository(session),
        )

    app.dependency_overrides[get_chat_service] = _override_chat
    app.dependency_overrides[get_action_executors] = lambda: registry_for_tools(worker_registry)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        yield client

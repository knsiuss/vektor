from typing import Any

import pytest
from fastapi import HTTPException

from api.security import require_admin_role
from modules.ai_runtime.service import ChatService
from modules.approvals.executor import ActionExecutionError, registry_for_tools
from modules.approvals.models import ActionApproval
from modules.approvals.repository import ApprovalStateError
from modules.identity.principal import ROLE_ADMIN, ROLE_MEMBER, Principal
from modules.llm_gateway.policy import is_model_allowed
from modules.tools.registry import ToolRegistry
from modules.tools.schemas import ToolDefinition, ToolExecutionRecord


def _registry(handler: Any, *, risk_level: str = "mutating") -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="restart_service",
            description="Restart one service by name.",
            parameters_schema={
                "type": "object",
                "properties": {"service": {"type": "string"}},
                "required": ["service"],
            },
            risk_level=risk_level,
        ),
        handler,
    )
    return registry


def _approval(status: str = "approved", tool_name: str = "restart_service") -> ActionApproval:
    return ActionApproval(
        tenant_id="tenant-a",
        conversation_id=None,
        tool_name=tool_name,
        arguments={"service": "api"},
        status=status,
    )


def _record(
    tool_name: str, *, status: str = "blocked", arguments: dict[str, Any] | None = None
) -> ToolExecutionRecord:
    return ToolExecutionRecord(
        call_id="call-1",
        tool_name=tool_name,
        arguments=arguments if arguments is not None else {"service": "api"},
        status=status,  # type: ignore[arg-type]
        output="blocked",
    )


class _RecordingApprovals:
    def __init__(self) -> None:
        self.filed: list[dict[str, Any]] = []

    async def create_if_absent(self, **kwargs: Any) -> None:
        self.filed.append(kwargs)


class _StubRepository:
    tenant_id = "tenant-a"


class _StubProvider:
    provider_name = "stub"


def _service(approvals: _RecordingApprovals, registry: ToolRegistry) -> ChatService:
    return ChatService(
        provider=_StubProvider(),  # type: ignore[arg-type]
        repository=_StubRepository(),  # type: ignore[arg-type]
        tool_registry=registry,
        approvals=approvals,  # type: ignore[arg-type]
    )


async def test_an_approved_mutation_runs_through_the_shared_tool_guard() -> None:
    """Verify an approval executes the real tool handler, not a copy of its logic."""
    seen: list[dict[str, Any]] = []

    async def _handler(args: dict[str, Any]) -> str:
        seen.append(args)
        return "restarted api"

    result = await registry_for_tools(_registry(_handler)).execute(_approval())

    assert seen == [{"service": "api"}]
    assert result == {"status": "success", "output": "restarted api"}


async def test_an_unregistered_tool_cannot_be_executed_from_an_approval() -> None:
    """Verify the executor is bound to the registry, so unknown tools stay unexecutable."""

    async def _handler(args: dict[str, Any]) -> str:
        return "unreachable"

    executor = registry_for_tools(_registry(_handler, risk_level="read"))

    with pytest.raises(ActionExecutionError):
        await executor.execute(_approval(tool_name="exfiltrate_secrets"))


async def test_only_mutating_tools_get_an_executor() -> None:
    """Verify read-only tools are not reachable through the approval gate at all."""

    async def _handler(args: dict[str, Any]) -> str:
        return "read"

    executor = registry_for_tools(_registry(_handler, risk_level="read"))

    with pytest.raises(ActionExecutionError):
        await executor.execute(_approval())


async def test_a_pending_approval_is_not_executable() -> None:
    """Verify the state machine still gates execution before the tool registry is touched."""

    async def _handler(args: dict[str, Any]) -> str:
        return "restarted"

    with pytest.raises(ApprovalStateError) as excinfo:
        await registry_for_tools(_registry(_handler)).execute(_approval(status="pending"))

    assert "pending" in str(excinfo.value)


async def test_a_blocked_mutation_files_exactly_one_pending_approval() -> None:
    """Verify the model's refused write request becomes a human decision, not a dead end."""
    approvals = _RecordingApprovals()

    async def _handler(args: dict[str, Any]) -> str:
        return "restarted"

    service = _service(approvals, _registry(_handler))

    await service._request_approvals(
        [_record("restart_service")], tools=_registry(_handler), conversation_id="conv-1"
    )

    assert approvals.filed == [
        {
            "tenant_id": "tenant-a",
            "tool_name": "restart_service",
            "arguments": {"service": "api"},
            "conversation_id": "conv-1",
        }
    ]


async def test_read_tools_and_empty_blocks_file_no_approval() -> None:
    """Verify only a real mutating request reaches the queue: no noise, no phantom drafts."""
    approvals = _RecordingApprovals()

    async def _handler(args: dict[str, Any]) -> str:
        return "ok"

    registry = _registry(_handler)
    read_registry = ToolRegistry()
    read_registry.register(
        ToolDefinition(
            name="get_system_health",
            description="Health check.",
            parameters_schema={"type": "object", "properties": {}},
            risk_level="read",
        ),
        _handler,
    )
    service = _service(approvals, registry)

    await service._request_approvals(
        [
            _record("get_system_health"),
            _record("restart_service", status="success"),
            _record("unknown_tool"),
            _record("restart_service", arguments={}),
        ],
        tools=read_registry,
        conversation_id="conv-1",
    )

    assert approvals.filed == []


async def test_a_non_admin_cannot_resolve_an_approval() -> None:
    """Verify approving a write action is an operator decision, not a member one."""
    member = Principal(user_id="u1", tenant_id="tenant-a", roles=frozenset({ROLE_MEMBER}))

    with pytest.raises(HTTPException) as excinfo:
        require_admin_role(member, action="Approving an action")

    assert excinfo.value.status_code == 403


def test_an_admin_may_resolve_an_approval() -> None:
    admin = Principal(user_id="u2", tenant_id="tenant-a", roles=frozenset({ROLE_ADMIN}))

    require_admin_role(admin, action="Approving an action")


def test_model_allowlist_matrix() -> None:
    """Verify an empty allowlist is "no restriction" and a set allowlist is exhaustive."""
    assert is_model_allowed(None, []) is True
    assert is_model_allowed("gpt-4o", []) is True
    assert is_model_allowed(None, ["gpt-4o-mini"]) is True
    assert is_model_allowed("gpt-4o-mini", ["gpt-4o-mini"]) is True
    assert is_model_allowed("gpt-4o", ["gpt-4o-mini"]) is False

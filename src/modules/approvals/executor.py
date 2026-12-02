from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from modules.approvals.models import ActionApproval
from modules.approvals.repository import validate_approval_transition
from modules.tools.registry import ToolRegistry

ActionHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class ActionExecutionError(Exception):
    """Raised when an approved action cannot be executed."""


class ActionExecutorRegistry:
    """Scoped registry of executable write actions guarded by Approval Gate."""

    def __init__(self) -> None:
        self._handlers: dict[str, ActionHandler] = {}

    def register(self, tool_name: str, handler: ActionHandler) -> None:
        self._handlers[tool_name] = handler

    async def execute(
        self, approval: ActionApproval, *, preclaimed: bool = False
    ) -> dict[str, Any]:
        """Execute an action strictly after it has been human-approved."""
        if not preclaimed or approval.status != "executed":
            validate_approval_transition(approval.status, "executed")
        handler = self._handlers.get(approval.tool_name)
        if handler is None:
            raise ActionExecutionError(f"No executor registered for tool {approval.tool_name!r}.")
        return await handler(approval.arguments)


def registry_for_tools(tools: ToolRegistry) -> ActionExecutorRegistry:
    """Bind every mutating tool to an executor that runs it through the tool guard.

    Registering from the live registry keeps one source of truth: a tool that is not
    registered there cannot be executed from an approval either.
    """
    registry = ActionExecutorRegistry()
    for definition in tools.list_definitions(include_mutating=True):
        if definition.risk_level != "mutating":
            continue
        registry.register(definition.name, _tool_executor(tools, definition.name))
    return registry


def _tool_executor(tools: ToolRegistry, tool_name: str) -> ActionHandler:
    async def _execute(arguments: dict[str, Any]) -> dict[str, Any]:
        record = await tools.execute(
            call_id=f"approval-{uuid4().hex[:12]}",
            tool_name=tool_name,
            raw_arguments=arguments,
            allow_mutating=True,
        )
        return {"status": record.status, "output": record.output}

    return _execute

import asyncio
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db_session, get_embedding_provider, get_principal
from api.security import require_admin_role
from core.netguard import validate as validate_netguard
from modules.approvals.executor import (
    ActionExecutionError,
    ActionExecutorRegistry,
    registry_for_tools,
)
from modules.approvals.models import ActionApproval
from modules.approvals.repository import (
    ApprovalNotFoundError,
    ApprovalRepository,
    ApprovalStateError,
)
from modules.conversations.repository import ConversationRepository
from modules.identity.principal import Principal
from modules.knowledge.repository import KnowledgeRepository
from modules.llm_gateway.ssrf import SSRFBlockedError
from modules.model_gateway.embeddings import EmbeddingProvider
from modules.tools.builtins import build_default_tool_registry

router = APIRouter(prefix="/api/v1/approvals", tags=["approvals"])


def get_action_executors(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
    embeddings: Annotated[EmbeddingProvider, Depends(get_embedding_provider)],
) -> ActionExecutorRegistry:
    """Build the approval executors for this caller's tenant.

    The mutating tools come from the same registry the chat path uses, so a tool that is
    not installed there cannot be run from an approval. Webhook delivery stays here: it
    needs the app's egress client and its own SSRF check.
    """
    tools = build_default_tool_registry(
        conversation_repo=ConversationRepository(session=session, principal=principal),
        knowledge_repo=KnowledgeRepository(
            session=session, embedding_provider=embeddings, principal=principal
        ),
        tenant_id=principal.tenant_id,
    )
    registry = registry_for_tools(tools)
    http_client = request.app.state.http_client

    async def _deliver_webhook(arguments: dict[str, Any]) -> dict[str, Any]:
        target = await asyncio.to_thread(
            validate_netguard,
            str(arguments.get("url", "")),
            ports=None,
            allow_loopback=False,
        )
        headers = {"Host": target.host_header()}
        extensions = {"sni_hostname": target.host} if target.scheme == "https" else None
        response = await http_client.post(
            target.connect_url(),
            headers=headers,
            json=arguments.get("body", {}),
            timeout=15.0,
            follow_redirects=False,
            extensions=extensions,
        )
        return {"status": "delivered", "status_code": response.status_code}

    registry.register("http_webhook", _deliver_webhook)
    return registry


class ApprovalCreateIn(BaseModel):
    tool_name: str = Field(min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)
    conversation_id: str | None = None


class ApprovalDecisionIn(BaseModel):
    decision: Literal["approved", "rejected"]


class ApprovalOut(BaseModel):
    id: str
    conversation_id: str | None
    tool_name: str
    arguments: dict[str, Any]
    status: str
    decided_by: str | None
    created_at: datetime
    decided_at: datetime | None


def _to_out(row: ActionApproval) -> ApprovalOut:
    return ApprovalOut(
        id=row.id,
        conversation_id=row.conversation_id,
        tool_name=row.tool_name,
        arguments=row.arguments,
        status=row.status,
        decided_by=row.decided_by,
        created_at=row.created_at,
        decided_at=row.decided_at,
    )


@router.get("", response_model=list[ApprovalOut])
async def list_approvals(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
    status_filter: str | None = Query(None, alias="status"),
) -> list[ApprovalOut]:
    rows = await ApprovalRepository(session).list_for_tenant(
        principal.tenant_id, status_filter=status_filter
    )
    return [_to_out(r) for r in rows]


@router.post("", response_model=ApprovalOut, status_code=status.HTTP_201_CREATED)
async def create_approval(
    payload: ApprovalCreateIn,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> ApprovalOut:
    row = await ApprovalRepository(session).create(
        tenant_id=principal.tenant_id,
        tool_name=payload.tool_name,
        arguments=payload.arguments,
        conversation_id=payload.conversation_id,
    )
    return _to_out(row)


@router.post("/{approval_id}/decision", response_model=ApprovalOut)
async def decide_approval(
    approval_id: str,
    payload: ApprovalDecisionIn,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> ApprovalOut:
    """Approve or reject a pending write-action draft."""
    require_admin_role(principal, action="Approving an action")
    try:
        row = await ApprovalRepository(session).decide(
            approval_id,
            tenant_id=principal.tenant_id,
            decision=payload.decision,
            decided_by=principal.user_id,
        )
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ApprovalStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _to_out(row)


@router.post("/{approval_id}/execute", response_model=ApprovalOut)
async def execute_approval(
    approval_id: str,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
    executors: Annotated[ActionExecutorRegistry, Depends(get_action_executors)],
) -> ApprovalOut:
    """Execute a previously approved write-action draft."""
    require_admin_role(principal, action="Executing an action")
    repo = ApprovalRepository(session)
    try:
        # Claim atomically BEFORE executing side effects so concurrent requests cannot
        # double-execute. If execution raises, the request transaction rolls back.
        row = await repo.claim_for_execution(approval_id, principal.tenant_id)
        await executors.execute(row, preclaimed=True)
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (ApprovalStateError, ActionExecutionError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SSRFBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _to_out(row)

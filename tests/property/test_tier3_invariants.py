"""Property and invariant tests for Tier 3 enterprise upgrades.

Proves:
- External MCP client blocks SSRF addresses/schemes before transport and refuses redirects;
  credentials are AES-GCM sealed per tenant+server.
- TenantSemanticCache strictly partitions by (tenant_id, model, scope_fingerprint) and invalidates.
- KnowledgeRepository.hybrid_search metadata filters strictly narrow results.
- Cron expression matcher and HMAC-SHA256 workflow webhook signature verifier invariants hold.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime

import httpx
import pytest
from cryptography.exceptions import InvalidTag
from hypothesis import given
from hypothesis import settings as h_settings
from hypothesis import strategies as st
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from core.database import Base
from modules.ai_runtime.semantic_cache import TenantSemanticCache
from modules.identity.principal import ROLE_MEMBER, Principal
from modules.knowledge.repository import KnowledgeRepository
from modules.mcp_client.client import ExternalMCPClient, MCPSSRFError
from modules.mcp_client.models import ExternalMCPServer  # noqa: F401
from modules.mcp_client.repository import ExternalMCPRepository
from modules.model_gateway.embeddings import LocalHashEmbeddingProvider
from modules.workflows.models import WorkflowDefinition
from modules.workflows.scheduler import (
    WorkflowScheduler,
    matches_cron,
    verify_workflow_webhook_signature,
)


@pytest.mark.parametrize(
    "blocked_url",
    [
        "https://127.0.0.1:8000/mcp",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/mcp",
        "http://93.184.216.34/mcp",
    ],
)
async def test_external_mcp_client_blocks_ssrf_before_network(blocked_url: str) -> None:
    """Private IPs, metadata hosts, and plain HTTP are rejected without firing HTTP."""
    called = 0

    def _handler(_req: httpx.Request) -> httpx.Response:
        nonlocal called
        called += 1
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"tools": []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http:
        client = ExternalMCPClient(allow_local=False, client=http)
        with pytest.raises(MCPSSRFError):
            await client.list_tools(blocked_url)
    assert called == 0


async def test_external_mcp_redirect_refused_and_repo_aad_bound() -> None:
    """Redirects raise MCPSSRFError; AES-GCM credentials reject cross-tenant decryption."""
    def _redirect_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_redirect_handler), follow_redirects=False
    ) as http:
        client = ExternalMCPClient(allow_local=False, client=http)
        with pytest.raises(MCPSSRFError):
            await client.list_tools("https://93.184.216.34/mcp")

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            repo = ExternalMCPRepository(session, master_key="enterprise-test-master-key")
            row = await repo.create_server(
                tenant_id="tenant-a",
                name="Jira MCP",
                base_url="https://93.184.216.34/mcp",
                auth_header="Bearer secret-token",
            )
            assert repo.decrypt_auth_header(row) == "Bearer secret-token"
            row.tenant_id = "tenant-b"
            with pytest.raises(InvalidTag):
                repo.decrypt_auth_header(row)
    finally:
        await engine.dispose()


def test_semantic_cache_partition_and_invalidation_invariant() -> None:
    """Cache hits never cross tenant, model, or scope boundaries and clear on invalidation."""
    cache = TenantSemanticCache(similarity_threshold=0.95, ttl_seconds=60.0)
    vec = [1.0, 0.0, 0.0]
    cache.put(
        tenant_id="tenant-a",
        model="gpt-4o",
        scope_fingerprint="scope-1",
        query_embedding=vec,
        response_text="tenant-a-secret-answer",
    )
    assert (
        cache.get(
            tenant_id="tenant-a", model="gpt-4o", scope_fingerprint="scope-1",
            query_embedding=[0.99, 0.01, 0.0],
        ) == "tenant-a-secret-answer"
    )
    misses = [
        ("tenant-b", "gpt-4o", "scope-1", vec),
        ("tenant-a", "claude-3", "scope-1", vec),
        ("tenant-a", "gpt-4o", "scope-2", vec),
        ("tenant-a", "gpt-4o", "scope-1", [0.0, 1.0, 0.0]),
    ]
    for tid, mdl, scp, emb in misses:
        hit = cache.get(tenant_id=tid, model=mdl, scope_fingerprint=scp, query_embedding=emb)
        assert hit is None
    assert cache.invalidate_tenant("tenant-a") >= 1
    assert (
        cache.get(
            tenant_id="tenant-a", model="gpt-4o", scope_fingerprint="scope-1", query_embedding=vec
        )
        is None
    )


async def test_knowledge_metadata_filtering_invariant() -> None:
    """Metadata filters (service, environment, doc_type) strictly partition hybrid retrieval."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            principal = Principal(user_id="u1", tenant_id="t1", roles=frozenset({ROLE_MEMBER}))
            repo = KnowledgeRepository(
                session=session,
                embedding_provider=LocalHashEmbeddingProvider(dim=32),
                principal=principal,
            )
            doc_billing = await repo.ingest_document(
                title="Billing Runbook",
                content="Restart billing worker queue during latency spikes.",
                doc_type="runbook",
                service="billing",
                environment="prod",
            )
            await repo.ingest_document(
                title="Auth FAQ",
                content="Restart auth session cache during latency spikes.",
                doc_type="faq",
                service="auth",
                environment="staging",
            )
            hits = await repo.hybrid_search(
                query="latency spikes restart",
                top_k=5,
                min_score=0.0,
                service="billing",
                environment="prod",
                doc_type="runbook",
            )
            assert {h.document_id for h in hits} == {doc_billing.id}

            empty = await repo.hybrid_search(
                query="latency spikes restart",
                top_k=5,
                min_score=0.0,
                service="auth",
                environment="prod",
            )
            assert empty == []
    finally:
        await engine.dispose()


def test_cron_scheduler_invariant() -> None:
    """Cron matcher evaluates ranges/steps accurately and scheduler filters enabled cron jobs."""
    wed_1030 = datetime(2026, 12, 2, 10, 30, tzinfo=UTC)
    wed_1031 = datetime(2026, 12, 2, 10, 31, tzinfo=UTC)
    assert matches_cron("*/15 9-17 * * 1-5", wed_1030) is True
    assert matches_cron("*/15 9-17 * * 1-5", wed_1031) is False
    assert matches_cron("invalid", wed_1030) is False

    wf_due = WorkflowDefinition(
        tenant_id="t1", owner_id="u1", name="due", trigger_type="cron",
        cron_expr="30 10 * * *", steps_json="[]", enabled=True,
    )
    wf_disabled = WorkflowDefinition(
        tenant_id="t1", owner_id="u1", name="disabled", trigger_type="cron",
        cron_expr="30 10 * * *", steps_json="[]", enabled=False,
    )
    due = WorkflowScheduler().due_workflows([wf_due, wf_disabled], wed_1030)
    assert [w.name for w in due] == ["due"]


@h_settings(max_examples=20, deadline=None)
@given(
    body=st.binary(min_size=1, max_size=200),
    secret=st.text(min_size=8, max_size=32),
)
def test_workflow_webhook_hmac_invariant(body: bytes, secret: str) -> None:
    """Valid HMAC-SHA256 signatures pass while tampered bodies or secrets fail."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    assert verify_workflow_webhook_signature(body, secret, digest) is True
    assert verify_workflow_webhook_signature(body, secret, f"sha256={digest}") is True
    assert verify_workflow_webhook_signature(body + b"x", secret, digest) is False
    assert verify_workflow_webhook_signature(body, secret + "!", digest) is False
    assert verify_workflow_webhook_signature(body, secret, "") is False

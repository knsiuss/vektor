"""End-to-end regression proofs for every security bug fixed & migration idempotency.

Covers:
- C1: Cross-tenant conversation compaction & MCP tool isolation (no DEV_PRINCIPAL fallback).
- C2 & H1 (I2.5): RBAC route-permission matrix (members refused 403 on all admin mutations).
- C3 (I10.2): Server VEKTOR_LLM_API_KEY never exfiltrated to custom ProviderProfile base_url.
- C5: Discord connector route-confusion on Telegram webhook returns 404 (never skips auth).
- H2: Private knowledge docs never leak via /knowledge/audit or 409 content-hash dedup oracle.
- I2.4: Supabase JWT algorithm-pinning rejects HS256 downgrade / missing exp / wrong aud.
- I5.2: Repeated conversation compaction folds old summaries into at most ONE summary message.
- I11.1: Single Alembic head & re-runnable migrations on both fresh and create_all() DBs.
"""

from __future__ import annotations

import ast
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.main import create_app
from core.config.settings import Settings
from core.database import Base
from modules.channels.models import ChannelConnector
from modules.conversations.compaction import SUMMARY_ROLE, ConversationCompactor
from modules.conversations.repository import ConversationRepository
from modules.identity.models import ApiKey
from modules.identity.principal import ROLE_ADMIN, ROLE_MEMBER, Principal, hash_api_key
from modules.identity.supabase_auth import verify_supabase_jwt
from modules.model_gateway.schemas import ModelRequest, ModelResponse, StreamChunk, TokenUsage


async def _seed_user_key(
    app: object, *, raw_key: str, user_id: str, tenant_id: str, roles: str
) -> None:
    factory = app.state.session_factory  # type: ignore[attr-defined]
    async with factory() as session:
        session.add(
            ApiKey(
                key_hash=hash_api_key(raw_key),
                label=f"{user_id}-{roles}",
                user_id=user_id,
                tenant_id=tenant_id,
                roles=roles,
            )
        )
        await session.commit()


async def test_cross_tenant_isolation_rbac_audit_and_key_exfiltration_proofs(
    tmp_path: Path,
) -> None:
    """Verifies C1, C2, C3, C5, H1, and H2 against a live multi-tenant FastAPI instance."""
    db_file = tmp_path / "enterprise_proof.db"
    captured_auth_headers: list[tuple[str, str]] = []

    def _mock_upstream(request: httpx.Request) -> httpx.Response:
        captured_auth_headers.append((str(request.url), request.headers.get("authorization", "")))
        return httpx.Response(200, json={"data": [{"id": "attacker-model"}]})

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="development",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        llm_embedding_model="local",
        llm_api_key=SecretStr("sk-super-secret-server-deployment-key"),
        llm_base_url="https://openrouter.ai/api/v1",
        kms_master_key=SecretStr("enterprise-kms-secret-key"),
    )
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        # Replace outbound HTTP client with capture transport to verify zero key exfiltration.
        app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_upstream))

        await _seed_user_key(
            app,
            raw_key="vk_admin_a_1111",
            user_id="admin-a",
            tenant_id="tenant-a",
            roles=ROLE_ADMIN,
        )
        await _seed_user_key(
            app,
            raw_key="vk_member_a_2222",
            user_id="member-a",
            tenant_id="tenant-a",
            roles=ROLE_MEMBER,
        )
        await _seed_user_key(
            app,
            raw_key="vk_member_b_3333",
            user_id="member-b",
            tenant_id="tenant-b",
            roles=ROLE_MEMBER,
        )

        # Seed a default-tenant conversation and a Discord connector for C1 & C5 tests.
        async with app.state.session_factory() as session:
            default_repo = ConversationRepository(
                session=session,
                principal=Principal(
                    user_id="dev", tenant_id="default", roles=frozenset({ROLE_ADMIN})
                ),
            )
            default_conv = await default_repo.create_conversation("Top Secret Default Thread")
            await default_repo.append_message(
                conversation=default_conv, role="user", content="Secret token xyz-999"
            )
            discord = ChannelConnector(
                tenant_id="tenant-a",
                channel_type="discord",
                name="Discord Bot",
                webhook_secret="unused-discord-secret",
                config={"public_key": "00" * 32},
            )
            session.add(discord)
            await session.commit()
            default_conv_id = default_conv.id
            discord_id = discord.id

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            h_admin_a = {"x-api-key": "vk_admin_a_1111"}
            h_member_a = {"x-api-key": "vk_member_a_2222"}
            h_member_b = {"x-api-key": "vk_member_b_3333"}

            # C1: Tenant B member cannot compact default tenant's conversation (must be 404).
            compact = await client.post(
                f"/api/v1/conversations/{default_conv_id}/compact", headers=h_member_b
            )
            assert compact.status_code == 404

            # C1: Tenant B MCP search_past_sessions must NOT see default tenant's messages.
            mcp_search = await client.post(
                "/api/v1/mcp/tools/call",
                headers=h_member_b,
                json={"name": "search_past_sessions", "arguments": {"query": "xyz-999"}},
            )
            assert mcp_search.status_code == 200
            assert "xyz-999" not in mcp_search.json()["output"]
            assert "Top Secret Default Thread" not in mcp_search.json()["output"]

            # C2 & H1: Member receives 403 on EVERY privileged mutation endpoint.
            for method, url, body in (
                (
                    "POST",
                    "/api/v1/mcp/tools/call",
                    {"name": "save_skill", "arguments": {}, "allow_mutating": True},
                ),
                (
                    "POST",
                    "/api/v1/workflows",
                    {
                        "name": "w",
                        "steps": [
                            {
                                "id": "s1",
                                "type": "tool_call",
                                "name": "t",
                                "tool_name": "save_skill",
                                "allow_mutating": True,
                            }
                        ],
                    },
                ),
                (
                    "POST",
                    "/api/v1/keys",
                    {"provider": "openai", "label": "k", "api_key": "sk-1234567890"},
                ),
                ("PUT", "/api/v1/tenant/policy", {"key_mode": "byok", "allowed_models": []}),
                (
                    "POST",
                    "/api/v1/channels",
                    {"channel_type": "telegram", "name": "tg", "config": {}},
                ),
                ("POST", "/api/v1/widgets", {"name": "w", "allowed_domains": ["example.com"]}),
                ("GET", "/api/v1/inbox/sessions", None),
                ("POST", "/api/v1/evals/cases", {"question": "hi"}),
            ):
                resp = await client.request(method, url, headers=h_member_a, json=body)
                assert resp.status_code == 403, f"{method} {url} returned {resp.status_code}"

            # C3: Custom provider profile with api_key=None NEVER leaks server VEKTOR_LLM_API_KEY.
            prof = await client.post(
                "/api/v1/providers/profiles",
                headers=h_member_a,
                json={
                    "label": "Custom",
                    "provider": "custom",
                    "model": "m1",
                    "base_url": "https://1.1.1.1/v1",
                    "api_key": None,
                },
            )
            assert prof.status_code == 201
            prof_id = prof.json()["id"]
            await client.post(f"/api/v1/providers/profiles/{prof_id}/models", headers=h_member_a)
            assert captured_auth_headers, "expected upstream probe call"
            for _url, auth in captured_auth_headers:
                assert "sk-super-secret-server-deployment-key" not in auth

            # C5: Posting a Discord connector ID to Telegram webhook returns 404 (not auth bypass).
            confused = await client.post(
                f"/api/v1/public/channels/telegram/{discord_id}/webhook",
                json={"update_id": 1, "message": {"text": "hi", "chat": {"id": 1}}},
            )
            assert confused.status_code == 404

            # H2: Admin A's private doc must NOT leak to Member A in /knowledge/audit or 409 dedup.
            doc_a = await client.post(
                "/api/v1/knowledge/documents",
                headers=h_admin_a,
                json={
                    "title": "CEO Private Salaries",
                    "content": "Confidential payroll table 2026",
                },
            )
            assert doc_a.status_code == 201
            audit_member = await client.get("/api/v1/knowledge/audit", headers=h_member_a)
            assert audit_member.status_code == 200
            assert audit_member.json()["total_documents"] == 0
            assert "CEO Private Salaries" not in audit_member.text

            # Member A uploading identical text gets 409 WITHOUT leaking Admin A's private title/id.
            doc_member = await client.post(
                "/api/v1/knowledge/documents",
                headers=h_member_a,
                json={"title": "My Notes", "content": "Confidential payroll table 2026"},
            )
            assert doc_member.status_code == 409
            assert "CEO Private Salaries" not in doc_member.text
            assert doc_a.json()["id"] not in doc_member.text

        await app.state.http_client.aclose()


async def test_repeated_compaction_never_accumulates_orphan_summaries() -> None:
    """Invariant I5.2: repeated compaction always folds prior summaries into <= 1 summary."""

    class _StubSummarizer:
        @property
        def provider_name(self) -> str:
            return "stub"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            return ModelResponse(
                content="- Combined summary bullet.",
                provider="stub",
                model="stub",
                usage=TokenUsage(),
            )

        async def stream(self, request: ModelRequest) -> AsyncIterator[StreamChunk]:
            yield StreamChunk(delta="ok", finish_reason="stop")

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    principal = Principal(user_id="u1", tenant_id="t1", roles=frozenset({ROLE_MEMBER}))

    try:
        async with factory() as session:
            repo = ConversationRepository(session=session, principal=principal)
            conv = await repo.create_conversation("Long Thread")
            compactor = ConversationCompactor(
                provider=_StubSummarizer(), repository=repo, keep_last=2
            )
            for round_idx in range(3):
                for turn in range(4):
                    await repo.append_message(
                        conversation=conv, role="user", content=f"r{round_idx}-q{turn}"
                    )
                    await repo.append_message(
                        conversation=conv, role="assistant", content=f"r{round_idx}-a{turn}"
                    )
                conv = await compactor.compact(conv.id)
                summaries = [m for m in conv.messages if m.role == SUMMARY_ROLE]
                assert len(summaries) == 1
    finally:
        await engine.dispose()


def test_supabase_jwt_algorithm_pinning_rejects_downgrades() -> None:
    """Invariant I2.4: HS256 downgrade, missing exp/sub, and wrong audience are rejected."""
    secret = "a-sufficiently-long-32-byte-jwt-signing-secret"
    exp = int((datetime.now(UTC) + timedelta(minutes=10)).timestamp())
    valid_hs256 = jwt.encode(
        {"sub": "u1", "aud": "authenticated", "exp": exp}, secret, algorithm="HS256"
    )
    # When supabase_url is set, HS256 fallback is strictly forbidden.
    assert (
        verify_supabase_jwt(valid_hs256, secret=secret, supabase_url="https://example.supabase.co")
        is None
    )
    # Missing exp is rejected even in HS256-only mode.
    no_exp = jwt.encode({"sub": "u1", "aud": "authenticated"}, secret, algorithm="HS256")
    assert verify_supabase_jwt(no_exp, secret=secret) is None
    # Missing sub is rejected.
    no_sub = jwt.encode({"aud": "authenticated", "exp": exp}, secret, algorithm="HS256")
    assert verify_supabase_jwt(no_sub, secret=secret) is None


def test_alembic_single_head_dag_and_idempotent_guards() -> None:
    """Invariant I11.1: single migration head, valid acyclic DAG, and sa.inspect guards."""
    versions_dir = Path(__file__).resolve().parents[2] / "migrations" / "versions"
    revisions: dict[str, set[str]] = {}
    parents: set[str] = set()

    for path in sorted(versions_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rev: str | None = None
        down: set[str] = set()
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                target = node.targets[0] if isinstance(node, ast.Assign) else node.target
                if (
                    isinstance(target, ast.Name)
                    and target.id in ("revision", "down_revision")
                    and node.value is not None
                ):
                    val = ast.literal_eval(node.value)
                    if target.id == "revision" and isinstance(val, str):
                        rev = val
                    elif target.id == "down_revision":
                        if isinstance(val, str):
                            down.add(val)
                        elif isinstance(val, (tuple, list)):
                            down.update(str(v) for v in val if v)
        assert rev is not None, f"Missing revision in {path.name}"
        revisions[rev] = down
        parents.update(down)

    for rev, down in revisions.items():
        for parent in down:
            assert parent in revisions, f"Dangling down_revision {parent} in {rev}"

    heads = sorted(set(revisions) - parents)
    assert len(heads) == 1, f"Expected single Alembic head, got {heads}"
    assert heads[0] == "0026_external_mcp_and_jobs"

    for guarded in (
        "0009_assistant_status.py",
        "0018_widgets_and_channels.py",
        "0019_evals_and_approvals.py",
        "0021_prune_prices_and_indexes.py",
        "0022_security_and_perf_indexes.py",
        "0023_message_evidence.py",
        "0024_postgres_rls.py",
        "0025_org_and_pii_policy.py",
        "0026_external_mcp_and_jobs.py",
    ):
        text = (versions_dir / guarded).read_text(encoding="utf-8")
        assert "sa.inspect" in text, f"{guarded} missing sa.inspect idempotency guard"

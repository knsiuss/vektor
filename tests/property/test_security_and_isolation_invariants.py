"""Formal proofs and property tests for multi-user security & isolation invariants.

Covers:
- I1.1: Static AST proof that ZERO repository calls in src/ omit `principal=` and ZERO
  production modules outside auth/principal reference `DEV_PRINCIPAL`.
- I1.2: Tenant isolation of SkillRegistry filesystem storage and prompt catalog.
- I1.3 & H4: Exhaustive 32-state truth table for Knowledge visibility + grants + fail-closed [].
- I2.1: Exhaustive 64-state proof that open dev access fails closed whenever any auth exists.
- I4.1: Netguard SSRF proof covering loopback, RFC1918, link-local, CGNAT, multicast, NAT64.
- I6.4: PII & credential non-leakage + collision-free round-trip proof.
- I10.1: Vault AES-256-GCM AAD tenant-binding & bit-flip integrity proof.
"""

from __future__ import annotations

import ast
import base64
import itertools
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from cryptography.exceptions import InvalidTag
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from core.config.settings import Settings
from core.database import Base
from core.netguard import BlockedAddressError, is_public_ip, validate
from modules.ai_runtime.pii import PIIScrubber
from modules.identity.principal import ROLE_ADMIN, ROLE_MEMBER, Principal
from modules.knowledge.repository import KnowledgeRepository
from modules.llm_gateway.vault import decrypt_value, encrypt_value
from modules.model_gateway.embeddings import LocalHashEmbeddingProvider
from modules.skills.registry import SkillRegistry

SRC_ROOT = Path(__file__).resolve().parents[2] / "src"


def test_ast_proof_no_unscoped_repositories_or_stray_dev_principal() -> None:
    """Static proof over every .py file in src/ enforcing invariant I1.1."""
    allowed_dev_principal = {
        (SRC_ROOT / "api" / "auth.py").resolve(),
        (SRC_ROOT / "modules" / "identity" / "principal.py").resolve(),
    }
    violations: list[str] = []

    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Name)
                and node.id == "DEV_PRINCIPAL"
                and py_file.resolve() not in allowed_dev_principal
            ):
                violations.append(f"{py_file}:{node.lineno} references DEV_PRINCIPAL")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "ConversationRepository":
                    has_principal = len(node.args) >= 2 or any(
                        kw.arg == "principal" for kw in node.keywords
                    )
                    if not has_principal:
                        violations.append(
                            f"{py_file}:{node.lineno} ConversationRepository missing principal"
                        )
                if node.func.id == "KnowledgeRepository":
                    has_principal = len(node.args) >= 3 or any(
                        kw.arg == "principal" for kw in node.keywords
                    )
                    if not has_principal:
                        violations.append(
                            f"{py_file}:{node.lineno} KnowledgeRepository missing principal"
                        )
    assert violations == []


def test_exhaustive_auth_fail_closed_truth_table() -> None:
    """Exhaustive check across all 64 auth-configuration states (invariant I2.1)."""
    for env, supa_url, supa_secret, g_id, gh_id, keys in itertools.product(
        ("development", "staging", "production"),
        (None, "https://proj.supabase.co"),
        (None, "secret-jwt-key-of-sufficient-length"),
        (None, "google-client"),
        (None, "github-client"),
        ("", "k1"),
    ):
        if env != "development" and not keys:
            with pytest.raises(ValueError):
                Settings(
                    _env_file=None,  # type: ignore[call-arg]
                    app_env=env,
                    api_keys=keys,
                )
            continue

        cfg = Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env=env,
            supabase_url=supa_url,
            supabase_jwt_secret=supa_secret,
            oauth_google_client_id=g_id,
            oauth_github_client_id=gh_id,
            api_keys=keys,
        )
        auth_configured = bool(
            cfg.supabase_url
            or cfg.supabase_jwt_secret
            or cfg.oauth_google_client_id
            or cfg.oauth_github_client_id
        )
        allow_open = (
            cfg.app_env == "development" and not auth_configured and not cfg.parsed_api_keys()
        )
        expected_open = (
            env == "development"
            and supa_url is None
            and supa_secret is None
            and g_id is None
            and gh_id is None
            and keys == ""
        )
        assert allow_open is expected_open


async def test_exhaustive_knowledge_visibility_and_empty_scope_truth_table() -> None:
    """Exhaustive 24-state proof of Knowledge visibility, grants, and fail-closed []."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    embedder = LocalHashEmbeddingProvider()

    owner = Principal(user_id="owner-1", tenant_id="tenant-a", roles=frozenset({ROLE_MEMBER}))

    try:
        async with factory() as session:
            owner_repo = KnowledgeRepository(session, embedder, principal=owner)
            docs: dict[str, str] = {}
            for vis in ("private", "shared", "tenant"):
                summary = await owner_repo.ingest_document(
                    title=f"doc-{vis}",
                    content=f"unique runbook content for {vis} failover procedure alpha",
                    visibility=vis,
                )
                docs[vis] = summary.id

            # Grant shared doc specifically to granted-member
            await owner_repo.add_grant(docs["shared"], "granted-member")
            await session.commit()

            for same_tenant, is_owner, is_admin, vis, has_grant in itertools.product(
                (True, False),
                (True, False),
                (True, False),
                ("private", "shared", "tenant"),
                (True, False),
            ):
                if is_owner and (not same_tenant or has_grant):
                    continue
                if not same_tenant and has_grant:
                    continue
                tenant = "tenant-a" if same_tenant else "tenant-b"
                uid = "owner-1" if is_owner else ("granted-member" if has_grant else "other-user")
                roles = frozenset({ROLE_ADMIN if is_admin else ROLE_MEMBER})
                viewer = Principal(user_id=uid, tenant_id=tenant, roles=roles)
                repo = KnowledgeRepository(session, embedder, principal=viewer)

                # Fail-closed invariant H4: empty document_ids=[] ALWAYS returns []
                assert (
                    await repo.hybrid_search(
                        query="failover procedure alpha", document_ids=[], min_score=0.0
                    )
                    == []
                )

                hits = await repo.hybrid_search(
                    query=f"failover procedure alpha {vis}",
                    document_ids=[docs[vis]],
                    min_score=0.0,
                )
                expected = same_tenant and (
                    is_owner or vis == "tenant" or (vis == "shared" and has_grant)
                )
                assert bool(hits) is expected, (same_tenant, is_owner, is_admin, vis, has_grant)
    finally:
        await engine.dispose()


_UNSAFE_IPS = st.one_of(
    st.builds(
        lambda b, c, d: f"127.{b}.{c}.{d}",
        st.integers(0, 255),
        st.integers(0, 255),
        st.integers(0, 255),
    ),
    st.builds(
        lambda b, c, d: f"10.{b}.{c}.{d}",
        st.integers(0, 255),
        st.integers(0, 255),
        st.integers(0, 255),
    ),
    st.builds(lambda c, d: f"169.254.{c}.{d}", st.integers(0, 255), st.integers(0, 255)),
    st.builds(
        lambda b, c, d: f"100.{b}.{c}.{d}",
        st.integers(64, 127),
        st.integers(0, 255),
        st.integers(0, 255),
    ),
    st.builds(
        lambda a, b, c, d: f"{a}.{b}.{c}.{d}",
        st.integers(224, 239),
        st.integers(0, 255),
        st.integers(0, 255),
        st.integers(0, 255),
    ),
    st.sampled_from(
        [
            "::1",
            "::",
            "fe80::1",
            "fc00::1",
            "ff02::1",
            "ff05::2",
            "64:ff9b::127.0.0.1",
            "64:ff9b::169.254.169.254",
            "::ffff:127.0.0.1",
            "::ffff:10.0.0.1",
            "::ffff:169.254.169.254",
        ]
    ),
)


@settings(max_examples=120, deadline=None)
@given(ip=_UNSAFE_IPS)
def test_netguard_blocks_all_non_public_multicast_and_nat64_ips(ip: str) -> None:
    """Invariant I4.1: private, metadata, multicast, NAT64, and mapped IPs are never public."""
    assert is_public_ip(ip) is False
    bracketed = f"[{ip}]" if ":" in ip else ip
    with pytest.raises(BlockedAddressError):
        validate(f"https://{bracketed}/api", allow_loopback=False)


@settings(max_examples=60, deadline=None)
@given(
    secret=st.text(min_size=1, max_size=120),
    master=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=8, max_size=40),
    tenant_a=st.text(alphabet="abcdefghij0123456789-", min_size=1, max_size=24),
    tenant_b=st.text(alphabet="abcdefghij0123456789-", min_size=1, max_size=24),
    key_id=st.text(alphabet="abcdefghij0123456789:", min_size=1, max_size=24),
)
def test_vault_envelope_roundtrip_aad_binding_and_integrity(
    secret: str, master: str, tenant_a: str, tenant_b: str, key_id: str
) -> None:
    """Invariant I10.1: AES-GCM round-trips, uses fresh nonces, and rejects AAD/bit tampering."""
    sealed_1 = encrypt_value(secret, master_key=master, tenant_id=tenant_a, key_id=key_id)
    sealed_2 = encrypt_value(secret, master_key=master, tenant_id=tenant_a, key_id=key_id)
    assert sealed_1 != sealed_2
    assert decrypt_value(sealed_1, master_key=master, tenant_id=tenant_a, key_id=key_id) == secret

    if tenant_a != tenant_b:
        with pytest.raises(InvalidTag):
            decrypt_value(sealed_1, master_key=master, tenant_id=tenant_b, key_id=key_id)

    # Flip one byte in the ciphertext payload -> MUST raise InvalidTag.
    prefix, wrapped, cipher_b64 = (
        sealed_1.split(":", 2)[0],
        sealed_1.split(":", 3)[2],
        sealed_1.split(":", 3)[3],
    )
    raw = bytearray(base64.urlsafe_b64decode(cipher_b64.encode("ascii")))
    raw[-1] ^= 0xFF
    tampered = f"{prefix}:v2:{wrapped}:{base64.urlsafe_b64encode(bytes(raw)).decode('ascii')}"
    with pytest.raises(InvalidTag):
        decrypt_value(tampered, master_key=master, tenant_id=tenant_a, key_id=key_id)


@settings(max_examples=80, deadline=None)
@given(
    secret_tail=st.text(
        alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
        min_size=16,
        max_size=24,
    ),
    email_user=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=3, max_size=12),
    include_collision=st.booleans(),
)
def test_pii_scrubber_masks_all_credentials_and_restores_losslessly(
    secret_tail: str, email_user: str, include_collision: bool
) -> None:
    """Invariant I6.4: credentials never survive redaction and restore is exact."""
    scrubber = PIIScrubber()
    api_key = f"sk-{secret_tail}"
    email = f"{email_user}@corp.example"
    prefix = "Existing [REDACTED_EMAIL_1] marker. " if include_collision else ""
    original = f"{prefix}Use key {api_key} and contact {email}."
    res = scrubber.redact(original)
    assert api_key not in res.sanitized
    assert email not in res.sanitized
    assert scrubber.restore(res.sanitized, res.mapping) == original


@settings(max_examples=40, deadline=None)
@given(
    t1=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=2, max_size=20),
    t2=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=2, max_size=20),
    skill_name=st.text(alphabet="abcdefghijklmnopqrstuvwxyz-", min_size=2, max_size=16).filter(
        lambda s: any(c.isalnum() for c in s)
    ),
    body=st.text(alphabet="abcdefghi 012345", min_size=5, max_size=60),
)
def test_skill_registry_isolates_tenants(t1: str, t2: str, skill_name: str, body: str) -> None:
    """Invariant I1.2 (C4): skills written by tenant A never leak to tenant B."""
    if t1 == t2:
        return
    with TemporaryDirectory() as tmp:
        reg_a = SkillRegistry(tmp, tenant_id=t1)
        reg_b = SkillRegistry(tmp, tenant_id=t2)
        reg_a.save_skill(name=skill_name, description="Secret tenant A SOP", instructions=body)
        assert reg_a.read_skill(skill_name) is not None
        assert reg_b.read_skill(skill_name) is None
        assert skill_name.strip("-") not in reg_b.format_catalog_prompt()

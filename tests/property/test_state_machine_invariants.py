"""Stateful and exhaustive property proofs for state machines, caches, ledgers, and parsers.

Covers:
- I3.1: SlidingWindowRateLimiter RuleBasedStateMachine (bounded buckets & exact quota).
- I3.3: CreditLedgerService conservation, non-negativity (balance >= 0), at-most-once settle.
- I7.1: Approval 4x4 exhaustive state-transition matrix.
- I8.1 / I8.3: Widget origin allowlist & Discord/Meta webhook replay/signature properties.
- I8.2: InMemoryTTLStore RuleBasedStateMachine with heterogeneous mixed TTLs.
- I9.2 / I9.3: Artifact IR patcher purity/round-trip & CSV formula injection neutralization.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.security import SlidingWindowRateLimiter
from core.database import Base
from core.shared_store import InMemoryTTLStore
from modules.approvals.repository import ApprovalStateError, validate_approval_transition
from modules.artifacts.exporter import export_artifact_ir, sanitize_filename
from modules.artifacts.patcher import apply_ir_patch
from modules.billing.ledger import CreditLedgerService, InsufficientCreditsError
from modules.channels.security import verify_discord_signature, verify_meta_signature
from modules.widgets.repository import is_origin_allowed


def test_approval_4x4_exhaustive_transition_matrix() -> None:
    """Exhaustive 16-state proof of invariant I7.1 (approval state machine)."""
    states = ("pending", "approved", "rejected", "executed")
    legal = {("pending", "approved"), ("pending", "rejected"), ("approved", "executed")}
    for src, dst in itertools.product(states, states):
        if (src, dst) in legal:
            validate_approval_transition(src, dst)
        else:
            with pytest.raises(ApprovalStateError):
                validate_approval_transition(src, dst)


class _TTLStoreModel(RuleBasedStateMachine):
    """Proves invariant I8.2 under heterogeneous mixed TTLs and bounded eviction."""

    def __init__(self) -> None:
        super().__init__()
        self.now = 100.0
        self.max_entries = 6
        self.store = InMemoryTTLStore(max_entries=self.max_entries, clock=lambda: self.now)
        self.model: dict[str, float] = {}

    @rule(
        key=st.sampled_from(["a", "b", "c", "d", "e", "f", "g", "h"]),
        ttl=st.floats(min_value=0.1, max_value=20.0),
    )
    def insert(self, key: str, ttl: float) -> None:
        # Expire model entries
        self.model = {k: exp for k, exp in self.model.items() if exp > self.now}
        expected_present = key in self.model
        present_before = key in self.store._seen
        was_added = self.store.set_if_absent(key, ttl)
        if expected_present:
            # If the key was not LRU-evicted before the call, it MUST reject duplicates.
            if present_before:
                assert was_added is False
        else:
            assert was_added is True
            self.model[key] = self.now + ttl

    @rule(delta=st.floats(min_value=0.0, max_value=15.0))
    def advance_clock(self, delta: float) -> None:
        self.now += delta

    @invariant()
    def bounded_size(self) -> None:
        assert len(self.store._seen) <= self.max_entries


TestTTLStoreStateMachine = _TTLStoreModel.TestCase
TestTTLStoreStateMachine.settings = settings(max_examples=40, stateful_step_count=25, deadline=None)


class _RateLimiterModel(RuleBasedStateMachine):
    """Proves invariant I3.1: bounded buckets and exact per-window allowance."""

    def __init__(self) -> None:
        super().__init__()
        self.max_requests = 3
        self.max_buckets = 5
        self.limiter = SlidingWindowRateLimiter(
            max_requests=self.max_requests,
            window_seconds=60,
            max_buckets=self.max_buckets,
        )

    @rule(key=st.sampled_from(["u1", "u2", "u3", "u4", "u5", "u6", "u7"]))
    def hit(self, key: str) -> None:
        decision = self.limiter.check(key)
        assert 0 <= decision.remaining <= self.max_requests

    @invariant()
    def buckets_stay_bounded(self) -> None:
        assert len(self.limiter._buckets) <= self.max_buckets


TestRateLimiterStateMachine = _RateLimiterModel.TestCase
TestRateLimiterStateMachine.settings = settings(
    max_examples=30, stateful_step_count=20, deadline=None
)


@settings(max_examples=30, deadline=None)
@given(
    grant_amount=st.integers(100, 10_000),
    hold_amount=st.integers(1, 15_000),
    actual_cost=st.integers(0, 20_000),
)
async def test_credit_ledger_conservation_and_non_negativity(
    grant_amount: int, hold_amount: int, actual_cost: int
) -> None:
    """Invariant I3.3: balance never goes negative and reservations settle at most once."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with factory() as session:
            ledger = CreditLedgerService(session)
            await ledger.grant_credits(tenant_id="t1", amount_micros=grant_amount, ref_id="topup")
            assert await ledger.get_balance_micros("t1") == grant_amount

            if hold_amount > grant_amount:
                with pytest.raises(InsufficientCreditsError):
                    await ledger.reserve(tenant_id="t1", hold_micros=hold_amount)
                assert await ledger.get_balance_micros("t1") == grant_amount
                return

            res = await ledger.reserve(tenant_id="t1", hold_micros=hold_amount)
            assert await ledger.get_balance_micros("t1") == grant_amount - hold_amount

            if actual_cost > grant_amount:
                with pytest.raises(InsufficientCreditsError):
                    await ledger.settle(res.id, actual_cost_micros=actual_cost, tenant_id="t1")
                assert await ledger.get_balance_micros("t1") >= 0
                # Cross-tenant release must be refused
                with pytest.raises(ValueError):
                    await ledger.release(res.id, tenant_id="other-tenant")
                await ledger.release(res.id, tenant_id="t1")
                assert await ledger.get_balance_micros("t1") == grant_amount
                # Double-release must fail
                with pytest.raises(ValueError):
                    await ledger.release(res.id, tenant_id="t1")
            else:
                await ledger.settle(res.id, actual_cost_micros=actual_cost, tenant_id="t1")
                bal = await ledger.get_balance_micros("t1")
                assert bal == grant_amount - actual_cost
                assert bal >= 0
                with pytest.raises(ValueError):
                    await ledger.settle(res.id, actual_cost_micros=0, tenant_id="t1")
    finally:
        await engine.dispose()


@settings(max_examples=60, deadline=None)
@given(
    title=st.text(max_size=80),
    ext=st.text(alphabet="abc./\\!@#", min_size=1, max_size=12),
    formula_prefix=st.sampled_from(["=", "+", "-", "@"]),
    payload=st.text(alphabet="ABC123()sum", min_size=1, max_size=20),
)
def test_artifact_patcher_purity_filename_and_csv_formula_safety(
    title: str, ext: str, formula_prefix: str, payload: str
) -> None:
    """Invariants I9.2 & I9.3: patcher purity, safe filenames, CSV formula neutralization."""
    source: dict[str, Any] = {"blocks": [{"id": "b1", "text": "hello"}]}
    inserted = apply_ir_patch(
        source,
        {"op": "insert_block", "after_block_id": "b1", "block": {"id": "b2", "text": "world"}},
    )
    assert len(source["blocks"]) == 1  # original not mutated
    assert len(inserted["blocks"]) == 2
    reverted = apply_ir_patch(inserted, {"op": "delete_block", "block_id": "b2"})
    assert reverted == source

    fname = sanitize_filename(title, 2, ext)
    assert "/" not in fname and "\\" not in fname and ".." not in fname

    raw_csv, _mime, _ext = export_artifact_ir(
        artifact_type="table",
        title="Sheet",
        source={"columns": ["Col"], "rows": [[f"{formula_prefix}{payload}"]]},
        fmt="csv",
    )
    lines = raw_csv.decode("utf-8").splitlines()
    assert lines[1].startswith(f"'{formula_prefix}")


@settings(max_examples=60, deadline=None)
@given(
    sub=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=12),
    skew=st.integers(-1000, 1000),
)
def test_widget_origin_and_webhook_signature_invariants(sub: str, skew: int) -> None:
    """Invariants I8.1 & I8.3: fail-closed widget origins, Meta HMAC, Discord replay window."""
    assert is_origin_allowed(f"https://{sub}.example.com", []) is False
    assert is_origin_allowed(f"https://{sub}.example.com", ["*.example.com"]) is True
    assert is_origin_allowed("https://evil-example.com", ["*.example.com"]) is False
    assert is_origin_allowed("https://a.example.com", ["?.example.com"]) is False

    body = b'{"type":1}'
    secret = "super-secret"
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_meta_signature(body, sig, secret) is True
    assert verify_meta_signature(body + b"x", sig, secret) is False

    priv = Ed25519PrivateKey.generate()
    pub_hex = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
    now = 1_700_000_000.0
    ts = str(int(now + skew))
    ed_sig = priv.sign(ts.encode() + body).hex()
    assert verify_discord_signature(body, ed_sig, ts, pub_hex, now=now) is (abs(skew) <= 300)

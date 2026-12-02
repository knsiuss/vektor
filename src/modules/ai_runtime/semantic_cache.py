"""Tenant- and scope-partitioned semantic response cache with TTL eviction."""

from __future__ import annotations

import threading
import time
from array import array
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass

from modules.knowledge import scoring

BucketKey = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class _CacheEntry:
    vector: scoring.Vector
    response_text: str
    expires_at: float


class TenantSemanticCache:
    """In-memory semantic cache partitioned strictly by (tenant_id, model, scope_fingerprint)."""

    def __init__(
        self,
        *,
        similarity_threshold: float = 0.95,
        ttl_seconds: float = 300.0,
        max_entries_per_tenant: int = 256,
    ) -> None:
        self._threshold = similarity_threshold
        self._ttl = ttl_seconds
        self._max_per_tenant = max_entries_per_tenant
        self._lock = threading.Lock()
        self._buckets: dict[BucketKey, OrderedDict[int, _CacheEntry]] = {}
        self._seq = 0

    def get(
        self,
        *,
        tenant_id: str,
        model: str,
        scope_fingerprint: str,
        query_embedding: Sequence[float],
    ) -> str | None:
        """Return a cached reply when cosine similarity meets threshold within the same tenant."""
        if not query_embedding:
            return None
        q_norm = scoring.norm(query_embedding)
        if q_norm == 0.0:
            return None
        now = time.monotonic()
        key: BucketKey = (tenant_id, model, scope_fingerprint)

        with self._lock:
            bucket = self._buckets.get(key)
            if not bucket:
                return None
            expired_ids = [eid for eid, entry in bucket.items() if entry.expires_at <= now]
            for eid in expired_ids:
                bucket.pop(eid, None)

            best_id: int | None = None
            best_score = self._threshold
            for eid, entry in bucket.items():
                score = scoring.cosine(query_embedding, q_norm, entry.vector)
                if score >= best_score:
                    best_score = score
                    best_id = eid
            if best_id is None:
                return None
            bucket.move_to_end(best_id)
            return bucket[best_id].response_text

    def put(
        self,
        *,
        tenant_id: str,
        model: str,
        scope_fingerprint: str,
        query_embedding: Sequence[float],
        response_text: str,
    ) -> None:
        """Store a cached reply under an isolated (tenant_id, model, scope_fingerprint) bucket."""
        if not query_embedding or not response_text:
            return
        values = array("d", (float(v) for v in query_embedding))
        vec_norm = scoring.norm(values)
        if vec_norm == 0.0:
            return
        key: BucketKey = (tenant_id, model, scope_fingerprint)
        entry = _CacheEntry(
            vector=scoring.Vector(values=values, norm=vec_norm),
            response_text=response_text,
            expires_at=time.monotonic() + self._ttl,
        )
        with self._lock:
            bucket = self._buckets.setdefault(key, OrderedDict())
            self._seq += 1
            bucket[self._seq] = entry
            while len(bucket) > self._max_per_tenant:
                bucket.popitem(last=False)

    def invalidate_tenant(self, tenant_id: str) -> int:
        """Evict all cached entries owned by ``tenant_id`` (e.g. after KB mutation)."""
        with self._lock:
            keys = [k for k in self._buckets if k[0] == tenant_id]
            for key in keys:
                self._buckets.pop(key, None)
            return len(keys)

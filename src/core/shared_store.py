import threading
import time
from collections import OrderedDict
from typing import Protocol


class KeyValueTTLStore(Protocol):
    """Shared TTL key-value interface (in-memory for dev, Redis for multi-worker prod)."""

    def set_if_absent(self, key: str, ttl_seconds: float) -> bool:
        """Atomically store key if absent/expired. Returns True if newly set, False if present."""
        ...


class InMemoryTTLStore:
    """Bounded in-memory TTL store for single-process development and tests.

    Entries are kept in insertion order, which is also expiry order when every caller
    uses the same TTL (the webhook deduplicator does). Pruning therefore walks the head
    only, so a flood of events cannot turn each insert into a full-table scan.
    """

    def __init__(self, max_entries: int = 5000) -> None:
        self._max_entries = max(1, max_entries)
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()

    def _drop_expired(self, now: float) -> None:
        while self._seen:
            item = next(iter(self._seen.items()))
            if item[1] > now:
                return
            self._seen.popitem(last=False)

    def set_if_absent(self, key: str, ttl_seconds: float) -> bool:
        now = time.monotonic()
        with self._lock:
            self._drop_expired(now)
            expires = self._seen.get(key)
            if expires is not None and expires > now:
                return False
            self._seen[key] = now + ttl_seconds
            self._seen.move_to_end(key)
            while len(self._seen) > self._max_entries:
                self._seen.popitem(last=False)
            return True

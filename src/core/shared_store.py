import heapq
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Protocol


class KeyValueTTLStore(Protocol):
    """Shared TTL key-value interface (in-memory for dev, Redis for multi-worker prod)."""

    def set_if_absent(self, key: str, ttl_seconds: float) -> bool:
        """Atomically store key if absent/expired. Returns True if newly set, False if present."""
        ...


class InMemoryTTLStore:
    """Bounded, thread-safe in-memory TTL store with O(log N) expiry heap.

    Handles heterogeneous TTLs without letting a long-TTL entry block eviction of
    shorter-TTL entries behind it.
    """

    def __init__(
        self,
        max_entries: int = 5000,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._max_entries = max(1, max_entries)
        self._clock = clock or time.monotonic
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._heap: list[tuple[float, str]] = []
        self._lock = threading.Lock()

    def _drop_expired(self, now: float) -> None:
        while self._heap and self._heap[0][0] <= now:
            exp, k = heapq.heappop(self._heap)
            current = self._seen.get(k)
            if current is not None and current == exp:
                self._seen.pop(k, None)

    def set_if_absent(self, key: str, ttl_seconds: float) -> bool:
        now = self._clock()
        with self._lock:
            self._drop_expired(now)
            expires = self._seen.get(key)
            if expires is not None and expires > now:
                return False
            deadline = now + max(0.0, ttl_seconds)
            self._seen[key] = deadline
            self._seen.move_to_end(key)
            heapq.heappush(self._heap, (deadline, key))
            while len(self._seen) > self._max_entries:
                self._seen.popitem(last=False)
            if len(self._heap) > self._max_entries * 4:
                self._heap = [(exp, k) for k, exp in self._seen.items()]
                heapq.heapify(self._heap)
            return True

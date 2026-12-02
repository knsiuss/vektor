"""Optional Redis-backed distributed TTL store and sliding-window rate limiter.

Falls back automatically to in-memory stores when ``VEKTOR_REDIS_URL`` is unset
or the ``redis`` optional extra is not installed.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from api.security import RateLimitDecision, SlidingWindowRateLimiter
from core.config.settings import Settings
from core.shared_store import InMemoryTTLStore, KeyValueTTLStore

logger = logging.getLogger(__name__)


def _create_sync_redis(redis_url: str) -> Any | None:
    try:
        import redis  # type: ignore[import-not-found]
    except ImportError:
        logger.warning(
            "VEKTOR_REDIS_URL set but 'redis' package is not installed; using in-memory fallback."
        )
        return None
    try:
        return redis.Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=1.5)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Redis connection init failed (%s); using in-memory fallback.", type(exc).__name__
        )
        return None


class RedisTTLStore:
    """Atomic SET NX EX deduplication store backed by Redis with local fallback."""

    def __init__(
        self,
        client: Any,
        *,
        prefix: str = "vektor:ttl:",
        fallback: KeyValueTTLStore | None = None,
    ) -> None:
        self._client = client
        self._prefix = prefix
        self._fallback = fallback or InMemoryTTLStore()

    def set_if_absent(self, key: str, ttl_seconds: float) -> bool:
        ttl = max(1, int(round(ttl_seconds)))
        try:
            created = self._client.set(f"{self._prefix}{key}", "1", nx=True, ex=ttl)
            return bool(created)
        except Exception:  # noqa: BLE001
            return self._fallback.set_if_absent(key, ttl_seconds)


class RedisSlidingWindowRateLimiter:
    """Multi-worker ZSET sliding-window rate limiter with in-memory fallback."""

    def __init__(
        self,
        client: Any,
        *,
        max_requests: int,
        window_seconds: int = 60,
        prefix: str = "vektor:rl:",
    ) -> None:
        self._client = client
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._prefix = prefix
        self._fallback = SlidingWindowRateLimiter(
            max_requests=max_requests,
            window_seconds=window_seconds,
        )

    def check(self, client_key: str) -> RateLimitDecision:
        now = time.time()
        cutoff = now - self._window_seconds
        key = f"{self._prefix}{client_key}"
        member = f"{now}:{uuid.uuid4().hex[:8]}"
        try:
            pipe = self._client.pipeline()
            pipe.zremrangebyscore(key, 0, cutoff)
            pipe.zcard(key)
            pipe.zadd(key, {member: now})
            pipe.expire(key, self._window_seconds + 1)
            results = pipe.execute()
            count = int(results[1])
            if count >= self._max_requests:
                self._client.zrem(key, member)
                return RateLimitDecision(
                    allowed=False,
                    limit=self._max_requests,
                    remaining=0,
                    reset_seconds=self._window_seconds,
                )
            remaining = max(0, self._max_requests - (count + 1))
            return RateLimitDecision(
                allowed=True,
                limit=self._max_requests,
                remaining=remaining,
                reset_seconds=self._window_seconds,
            )
        except Exception:  # noqa: BLE001
            return self._fallback.check(client_key)


def build_ttl_store(settings: Settings, *, max_entries: int = 5000) -> KeyValueTTLStore:
    """Return a Redis-backed TTL store when VEKTOR_REDIS_URL is configured, else in-memory."""
    fallback = InMemoryTTLStore(max_entries=max_entries)
    if settings.redis_url and settings.redis_url.strip():
        client = _create_sync_redis(settings.redis_url.strip())
        if client is not None:
            return RedisTTLStore(client, fallback=fallback)
    return fallback


def build_rate_limiter(
    settings: Settings,
    *,
    max_requests: int | None = None,
    window_seconds: int = 60,
) -> SlidingWindowRateLimiter | RedisSlidingWindowRateLimiter:
    """Return a Redis-backed sliding-window limiter when VEKTOR_REDIS_URL is set."""
    limit = max_requests if max_requests is not None else settings.rate_limit_per_minute
    if settings.redis_url and settings.redis_url.strip():
        client = _create_sync_redis(settings.redis_url.strip())
        if client is not None:
            return RedisSlidingWindowRateLimiter(
                client, max_requests=limit, window_seconds=window_seconds
            )
    return SlidingWindowRateLimiter(max_requests=limit, window_seconds=window_seconds)

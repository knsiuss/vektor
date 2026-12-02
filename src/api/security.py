import hmac
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse

from modules.identity.principal import Principal


@dataclass(frozen=True)
class RateLimitDecision:
    """Outcome of a single sliding-window rate limit evaluation."""

    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int


class SlidingWindowRateLimiter:
    """Per-client sliding-window rate limiter, safe across threads.

    The middleware runs on both the event loop and the threadpool, so the bucket map is
    guarded, and it is bounded: an attacker rotating client keys must not be able to grow
    it without limit.
    """

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: int = 60,
        max_buckets: int = 10_000,
    ) -> None:
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._max_buckets = max(1, max_buckets)
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, client_key: str) -> RateLimitDecision:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            bucket = self._buckets.get(client_key)
            if bucket is None:
                bucket = deque()
                self._buckets[client_key] = bucket
                while len(self._buckets) > self._max_buckets:
                    self._buckets.popitem(last=False)
            else:
                self._buckets.move_to_end(client_key)

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self._max_requests:
                oldest = bucket[0]
                reset_after = max(1, int((oldest + self._window_seconds) - now))
                return RateLimitDecision(
                    allowed=False,
                    limit=self._max_requests,
                    remaining=0,
                    reset_seconds=reset_after,
                )

            bucket.append(now)
            remaining = max(0, self._max_requests - len(bucket))
            return RateLimitDecision(
                allowed=True,
                limit=self._max_requests,
                remaining=remaining,
                reset_seconds=self._window_seconds,
            )


def extract_presented_api_key(request: Request) -> str | None:
    """Read API key from X-API-Key header or Authorization Bearer token."""
    direct = request.headers.get("X-API-Key")
    if direct and direct.strip():
        return direct.strip()

    auth = request.headers.get("Authorization")
    if auth and auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        if token:
            return token
    return None


def verify_api_key(
    presented: str | None,
    valid_keys: tuple[str, ...],
    *,
    allow_open: bool = False,
) -> bool:
    """Verify presented key using constant-time comparison; fail closed when unconfigured."""
    if not valid_keys:
        return allow_open
    if not presented:
        return False

    matched = False
    for expected in valid_keys:
        if hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8")):
            matched = True
    return matched


def require_admin_role(principal: Principal, *, action: str) -> None:
    """Refuse an operator-level action for a non-admin caller.

    Several request-body fields and endpoints hand the caller write access to the host, so
    the role check has to live in one place rather than at each call site.
    """
    if not principal.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{action} requires the admin role.",
        )


def build_unauthorized_response() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": "Invalid or missing Vektor API key."},
    )


def build_rate_limited_response(decision: RateLimitDecision) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"detail": "Rate limit exceeded. Please retry later."},
        headers={
            "X-RateLimit-Limit": str(decision.limit),
            "X-RateLimit-Remaining": "0",
            "Retry-After": str(decision.reset_seconds),
        },
    )

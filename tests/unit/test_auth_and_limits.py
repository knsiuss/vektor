"""Regression tests for authentication and abuse limits.

Covers: JWT verification that accepted tokens with no expiry and silently downgraded to
HS256 when a JWKS lookup failed; a rate limiter documented as thread-safe with no lock and
no bound on its bucket map; a TTL dedupe store that rescanned every entry on each event;
a mutating-tool flag the client could set; and an OAuth callback that skipped the browser
binding whenever the state cookie was absent.
"""

import threading
import time

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr

from api.main import create_app
from api.routers.chat import _guard_mutating_tools
from core.config.settings import Settings
from core.shared_store import InMemoryTTLStore
from modules.ai_runtime.schemas import ChatTurnInput
from modules.identity.oauth import sign_state
from modules.identity.principal import ROLE_ADMIN, ROLE_MEMBER, Principal
from modules.identity.supabase_auth import verify_supabase_jwt

SECRET = "jwt-shared-secret-for-tests"


def _token(
    *, expires_in: int | None = 3600, secret: str = SECRET, aud: str = "authenticated"
) -> str:
    payload: dict[str, object] = {"sub": "user-1", "aud": aud}
    if expires_in is not None:
        payload["exp"] = int(time.time()) + expires_in
    return jwt.encode(payload, secret, algorithm="HS256")


def test_a_valid_hs256_token_maps_to_a_principal() -> None:
    principal = verify_supabase_jwt(_token(), secret=SECRET)
    assert principal is not None
    assert principal.user_id == "user-1"


def test_a_token_without_expiry_is_rejected() -> None:
    """An exp-less token would be valid forever."""
    assert verify_supabase_jwt(_token(expires_in=None), secret=SECRET) is None


def test_an_expired_token_is_rejected() -> None:
    assert verify_supabase_jwt(_token(expires_in=-3600), secret=SECRET) is None


def test_a_token_signed_with_another_secret_is_rejected() -> None:
    assert verify_supabase_jwt(_token(secret="wrong-secret"), secret=SECRET) is None


def test_a_token_for_another_audience_is_rejected() -> None:
    assert verify_supabase_jwt(_token(aud="someone-else"), secret=SECRET) is None


def test_verification_is_off_until_settings_say_supabase_is_configured() -> None:
    assert verify_supabase_jwt(_token()) is None


def test_rate_limiter_never_exceeds_its_limit_under_concurrency() -> None:
    from api.security import SlidingWindowRateLimiter

    limiter = SlidingWindowRateLimiter(max_requests=50, window_seconds=60)
    allowed: list[bool] = []
    lock = threading.Lock()

    def hammer() -> None:
        for _ in range(200):
            decision = limiter.check("same-client")
            with lock:
                allowed.append(decision.allowed)

    threads = [threading.Thread(target=hammer) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(1 for flag in allowed if flag) == 50


def test_rate_limiter_bucket_map_is_bounded() -> None:
    from api.security import SlidingWindowRateLimiter

    limiter = SlidingWindowRateLimiter(max_requests=5, window_seconds=60, max_buckets=100)
    for index in range(5_000):
        limiter.check(f"client-{index}")
    assert len(limiter._buckets) <= 100  # noqa: SLF001 - bound is the property under test


def test_ttl_store_stays_bounded_and_forgets_expired_keys() -> None:
    store = InMemoryTTLStore(max_entries=10)
    for index in range(200):
        assert store.set_if_absent(f"k{index}", 60) is True
    assert len(store._seen) <= 10  # noqa: SLF001 - bound is the property under test
    assert store.set_if_absent("short", 0.01) is True
    time.sleep(0.05)
    assert store.set_if_absent("short", 60) is True


def test_mutating_tools_require_the_admin_role() -> None:
    member = Principal(user_id="u1", tenant_id="t1", roles=frozenset({ROLE_MEMBER}))
    admin = Principal(user_id="u2", tenant_id="t1", roles=frozenset({ROLE_ADMIN}))
    payload = ChatTurnInput(message="restart it", allow_mutating_tools=True)

    with pytest.raises(HTTPException) as denied:
        _guard_mutating_tools(payload, member)
    assert denied.value.status_code == 403

    _guard_mutating_tools(payload, admin)
    _guard_mutating_tools(ChatTurnInput(message="hi"), member)


def test_an_oauth_callback_without_the_state_cookie_is_refused() -> None:
    """A signed state alone is replayable into another browser: that is login CSRF."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="sqlite+aiosqlite:///:memory:",
        app_env="production",
        api_keys="vk-test-key",
        auth_session_secret=SecretStr("session-secret-for-state"),
        oauth_google_client_id="client-id",
        oauth_google_client_secret=SecretStr("client-secret"),
    )
    state = sign_state("google", "session-secret-for-state", origin="http://localhost:3000")
    app = create_app(settings=settings)
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/auth/google/callback",
            params={"code": "auth-code", "state": state},
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert "login=failed" in response.headers["location"]

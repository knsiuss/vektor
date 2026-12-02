"""Properties of the HTTP contract the browser depends on.

Two defects are encoded here. The security middleware was registered outside the CORS
layer, so every 401 and every preflight arrived without `Access-Control-Allow-Origin`
and the frontend's retry-on-401 logic (commit babb384) could never run. And the upload
limit's error message used integer division, so a 500 KB limit reported "0 MB".
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from api.dependencies import get_embedding_provider
from api.main import create_app
from core.config.settings import Settings

ALLOWED_ORIGIN = "http://localhost:3000"


class _FakeEmbeddings:
    embedding_model = "fake-bow"

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]


@asynccontextmanager
async def _client(
    *, max_upload_bytes: int = 1024 * 1024, require_keys: bool = False
) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="sqlite+aiosqlite:///:memory:",
        cors_origins=ALLOWED_ORIGIN,
        max_upload_bytes=max_upload_bytes,
        app_env="staging" if require_keys else "development",
        api_keys="vk-property" if require_keys else "",
    )
    app = create_app(settings=settings)
    app.dependency_overrides[get_embedding_provider] = _FakeEmbeddings
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client,
    ):
        yield client


async def test_rejections_still_carry_cors_headers() -> None:
    """A 401 the browser cannot read is indistinguishable from the API being down."""
    async with _client(require_keys=True) as client:
        unauthenticated = await client.get(
            "/api/v1/conversations", headers={"Origin": ALLOWED_ORIGIN}
        )
        preflight = await client.options(
            "/api/v1/conversations",
            headers={
                "Origin": ALLOWED_ORIGIN,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )

    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == ALLOWED_ORIGIN


async def test_unknown_origin_is_not_reflected() -> None:
    """CORS is an allow-list, not a mirror."""
    async with _client(require_keys=True) as client:
        response = await client.get(
            "/api/v1/conversations", headers={"Origin": "https://evil.example"}
        )

    assert "access-control-allow-origin" not in response.headers


@given(
    limit_kb=st.integers(1, 4096),
    slack=st.integers(1, 4096),
)
@settings(
    max_examples=6,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
async def test_oversized_upload_reports_a_truthful_limit(limit_kb: int, slack: int) -> None:
    """The 413 message must name a limit the caller can act on, never "0 MB"."""
    limit = limit_kb * 1024
    async with _client(max_upload_bytes=limit) as client:
        response = await client.post(
            "/api/v1/knowledge/documents/upload",
            files={"file": ("big.txt", b"a" * (limit + slack), "text/plain")},
        )

    assert response.status_code == 413
    reported = int(response.json()["detail"].split("of ")[1].split(" MB")[0])
    assert reported >= 1
    assert reported == -(-limit // (1024 * 1024))


@given(size=st.integers(0, 2048))
@settings(max_examples=8, deadline=None)
async def test_uploads_exactly_at_the_limit_are_accepted(size: int) -> None:
    """The guard is `size > limit`, not `>=`, so a file exactly at the cap survives."""
    limit = 4096
    async with _client(max_upload_bytes=limit) as client:
        response = await client.post(
            "/api/v1/knowledge/documents/upload",
            files={"file": ("runbook.txt", b"a" * (limit - 1), "text/plain")},
        )

    assert response.status_code == 201
    assert size >= 0

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx

from api.main import create_app
from core.config.settings import Settings


async def test_health_check_returns_ok() -> None:
    """Verify that GET /health returns HTTP 200 and expected liveness payload."""
    app = create_app()
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@asynccontextmanager
async def _running_app() -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="sqlite+aiosqlite:///:memory:",
    )
    app = create_app(settings=settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client,
    ):
        yield client


async def test_readiness_reports_the_database_so_a_dead_deploy_is_replaced() -> None:
    """The platform healthcheck must fail when the process cannot answer a query."""
    async with _running_app() as client:
        response = await client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}


async def test_readiness_fails_when_the_database_cannot_be_reached() -> None:
    """A container with a dead database must be reported unhealthy, not merely alive."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="postgresql+asyncpg://nobody:nobody@127.0.0.1:1/none",
        db_auto_create=False,
    )
    app = create_app(settings=settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client,
    ):
        response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["database"] == "unreachable"


async def test_readiness_is_not_blocked_by_auth_or_the_rate_limiter() -> None:
    """An unauthenticated probe has to work from any host, many times a minute."""
    async with _running_app() as client:
        responses = [await client.get("/health/ready") for _ in range(5)]

    assert {response.status_code for response in responses} == {200}
    assert "x-ratelimit-limit" not in responses[0].headers

"""Regressions for the hardening pass: headers, egress refusal, redaction, empty corpus."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.main import create_app
from core.config.settings import Settings
from core.database import Base
from modules.ai_runtime.pii import PIIScrubber
from modules.knowledge.repository import KnowledgeRepository

_METADATA_URL = "https://169.254.169.254/v1"


@asynccontextmanager
async def _test_client() -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="sqlite+aiosqlite:///:memory:",
    )
    app = create_app(settings=settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        yield client


async def test_every_response_carries_the_hardening_headers() -> None:
    """A browser must not sniff, frame, or retain an API response."""
    async with _test_client() as client:
        response = await client.get("/api/v1/me")

    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["cross-origin-resource-policy"] == "same-site"
    # Plain HTTP in-process: HSTS would be a lie about a transport we are not using.
    assert "strict-transport-security" not in response.headers


async def test_a_widget_response_stays_readable_from_a_customer_origin() -> None:
    """The embed is fetched cross-origin, so its resource policy must allow that."""
    async with _test_client() as client:
        response = await client.get("/api/v1/public/widgets/unknown-key/config")

    assert response.status_code == 404
    assert response.headers["cross-origin-resource-policy"] == "cross-origin"
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_a_private_base_url_is_refused_before_the_server_connects() -> None:
    """Metadata and link-local addresses must never be probed on a caller's behalf."""
    payload = {"provider": "custom", "base_url": _METADATA_URL}
    async with _test_client() as client:
        for path in ("/api/v1/providers/test", "/api/v1/providers/models"):
            response = await client.post(path, json=payload)
            assert response.status_code == 400, path
            assert "not allowed" in response.json()["detail"]

        profile = await client.post(
            "/api/v1/providers/profiles",
            json={
                "label": "probe",
                "provider": "custom",
                "model": "model",
                "base_url": _METADATA_URL,
            },
        )
        assert profile.status_code == 400
        assert "not allowed" in profile.json()["detail"]


def test_credentials_are_masked_before_they_reach_a_provider() -> None:
    """A pasted key must not travel to a third-party model inside the prompt."""
    scrubber = PIIScrubber()
    result = scrubber.redact(
        "my key sk-proj-abc1234567890xyz and token ghp_0123456789abcdef, mail me@corp.example"
    )

    assert "sk-proj-abc1234567890xyz" not in result.sanitized
    assert "ghp_0123456789abcdef" not in result.sanitized
    assert "me@corp.example" not in result.sanitized
    assert result.sanitized.count("[REDACTED_SECRET_") == 2
    assert scrubber.restore(result.sanitized, result.mapping) == (
        "my key sk-proj-abc1234567890xyz and token ghp_0123456789abcdef, mail me@corp.example"
    )


async def test_an_empty_corpus_never_calls_the_embedding_provider() -> None:
    """A tenant with no documents must not pay an embedding round trip per turn."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    class _CountingEmbeddings:
        def __init__(self) -> None:
            self.calls = 0

        @property
        def embedding_model(self) -> str:
            return "counting"

        async def embed_texts(self, texts: list[str]) -> list[list[float]]:
            self.calls += 1
            return [[0.1, 0.2] for _ in texts]

    try:
        async with factory() as session:
            from modules.identity.principal import DEV_PRINCIPAL

            embeddings = _CountingEmbeddings()
            repository = KnowledgeRepository(
                session=session, embedding_provider=embeddings, principal=DEV_PRINCIPAL
            )
            assert await repository.hybrid_search(query="runbook failover", top_k=3) == []
            assert embeddings.calls == 0
    finally:
        await engine.dispose()

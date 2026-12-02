"""Properties of channel webhook authentication.

Every gate in `channel_webhooks.py` was conditional on the secret being *presentable*:
`if presented and not compare_digest(...)` skipped verification for a request that sent
no header, and the Meta/Discord checks were skipped entirely when the connector had no
`app_secret`/`public_key` configured. Public webhook routes bypass API-key auth, so the
result was anonymous message injection into any tenant's channel (audit invariant I41).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import Request
from hypothesis import given, settings
from hypothesis import strategies as st

from api.dependencies import get_chat_service_factory, get_embedding_provider
from api.main import create_app
from core.config.settings import Settings
from modules.ai_runtime.service import ChatService
from modules.conversations.repository import ConversationRepository
from modules.identity.principal import hash_api_key
from modules.identity.repository import ApiKeyRepository

API_KEY = "vk_channels_property"
TELEGRAM_UPDATE = {
    "update_id": 991,
    "message": {
        "message_id": 5,
        "from": {"id": 4242, "is_bot": False, "first_name": "Ops"},
        "chat": {"id": 4242, "type": "private"},
        "text": "what is the restart runbook?",
    },
}


class _FakeEmbeddings:
    embedding_model = "fake-bow"

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]


class _EchoProvider:
    """Reply without a network call so the webhook path can be exercised offline."""

    async def generate(self, request):  # noqa: ANN001, ANN201 - test double
        from modules.model_gateway.schemas import ModelResponse

        return ModelResponse(
            content="Restart the worker with systemctl restart vektor.",
            model="echo",
            provider="echo",
            tool_calls=[],
        )


class _Recorder(list[str]):
    """Collects the identity each turn was executed as."""

    def factory(self, request: Request):  # noqa: ANN201 - test double
        def _build(session):  # noqa: ANN001, ANN202 - test double
            acting = getattr(request.state, "acting_principal", None)
            self.append("" if acting is None else acting.user_id)
            return ChatService(
                provider=_EchoProvider(),
                repository=ConversationRepository(session=session, principal=acting),
            )

        return _build


@asynccontextmanager
async def _connector() -> AsyncIterator[tuple[httpx.AsyncClient, str, str, _Recorder]]:
    """Yield a client, a telegram connector id, its secret, and the acting-identity log."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="sqlite+aiosqlite:///:memory:",
        api_keys=API_KEY,
        app_env="staging",
    )
    app = create_app(settings=settings)
    app.dependency_overrides[get_embedding_provider] = _FakeEmbeddings
    identities = _Recorder()
    app.dependency_overrides[get_chat_service_factory] = identities.factory
    async with app.router.lifespan_context(app):
        async with app.state.session_factory() as session:
            await ApiKeyRepository(session).create(
                tenant_id="acme",
                user_id="alice",
                key_hash=hash_api_key(API_KEY),
                roles="admin",
                label=None,
                expires_at=None,
            )
            await session.commit()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            created = await client.post(
                "/api/v1/channels",
                json={"channel_type": "telegram", "name": "support", "config": {}},
                headers={"X-API-Key": API_KEY},
            )
            assert created.status_code == 201, created.text
            connector_id = created.json()["id"]
            async with app.state.session_factory() as session:
                secret = (
                    await session.execute(
                        __import__("sqlalchemy").text(
                            "SELECT webhook_secret FROM channel_connectors WHERE id = :id"
                        ),
                        {"id": connector_id},
                    )
                ).scalar_one()
            yield client, connector_id, str(secret), identities


def _webhook_path(connector_id: str) -> str:
    return f"/api/v1/public/channels/telegram/{connector_id}/webhook"


async def test_a_webhook_without_the_secret_is_refused() -> None:
    """The historical bug: no header meant no verification."""
    async with _connector() as (client, connector_id, _secret, _identities):
        response = await client.post(_webhook_path(connector_id), json=TELEGRAM_UPDATE)

    assert response.status_code == 403


@given(guess=st.text(alphabet="0123456789abcdef", min_size=1, max_size=48))
@settings(max_examples=8, deadline=None)
async def test_a_webhook_with_a_wrong_secret_is_refused(guess: str) -> None:
    async with _connector() as (client, connector_id, secret, _identities):
        if guess == secret:
            return
        response = await client.post(
            _webhook_path(connector_id),
            json=TELEGRAM_UPDATE,
            headers={"X-Telegram-Bot-Api-Secret-Token": guess},
        )

    assert response.status_code == 403


async def test_a_webhook_with_the_right_secret_passes_the_gate() -> None:
    """Fail-closed must not become fail-always."""
    async with _connector() as (client, connector_id, secret, _identities):
        response = await client.post(
            _webhook_path(connector_id),
            json=TELEGRAM_UPDATE,
            headers={"X-Telegram-Bot-Api-Secret-Token": secret},
        )

    assert response.status_code == 200
    assert response.json() == {"ok": True}


async def test_the_turn_runs_as_the_sender_not_the_webhook_identity() -> None:
    """The conversation belongs to the sender; the webhook identity must not be used."""
    async with _connector() as (client, connector_id, secret, identities):
        response = await client.post(
            _webhook_path(connector_id),
            json=TELEGRAM_UPDATE,
            headers={"X-Telegram-Bot-Api-Secret-Token": secret},
        )

    assert response.status_code == 200
    assert identities, "the channel turn must run through the chat service"
    assert all(identity.endswith(":4242") for identity in identities)

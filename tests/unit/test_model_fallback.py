"""Fallback routing must only retry failures that can succeed on another model."""

from collections.abc import AsyncIterator

import pytest

from modules.model_gateway.exceptions import ProviderResponseError
from modules.model_gateway.fallback import FallbackLLMProvider
from modules.model_gateway.schemas import (
    ChatMessage,
    ModelRequest,
    ModelResponse,
    StreamChunk,
    TokenUsage,
)


class _StubProvider:
    """Records each model it was asked for and fails according to the scripted errors."""

    def __init__(self, errors: list[Exception | None]) -> None:
        self._errors = list(errors)
        self.requested_models: list[str | None] = []

    @property
    def provider_name(self) -> str:
        return "stub"

    def _next_error(self) -> Exception | None:
        return self._errors.pop(0) if self._errors else None

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requested_models.append(request.model)
        error = self._next_error()
        if error is not None:
            raise error
        return ModelResponse(
            content="ok",
            provider=self.provider_name,
            model=request.model or "stub",
            usage=TokenUsage(),
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamChunk]:
        self.requested_models.append(request.model)
        error = self._next_error()
        if error is not None:
            raise error
        yield StreamChunk(delta="ok", model=request.model or "stub")


def _request() -> ModelRequest:
    return ModelRequest(messages=[ChatMessage(role="user", content="ping")], model="primary/model")


def _rejection() -> ProviderResponseError:
    return ProviderResponseError(
        "Model 'primary/model' is not available on provider 'stub'.",
        provider="stub",
        retryable=False,
        status_code=404,
        model="primary/model",
    )


async def test_non_retryable_error_does_not_try_fallbacks() -> None:
    """A rejected model id fails the same way everywhere, so one call is enough."""
    stub = _StubProvider([_rejection()])
    provider = FallbackLLMProvider(stub, fallback_models=("backup/model",))

    with pytest.raises(ProviderResponseError):
        await provider.generate(_request())

    assert stub.requested_models == ["primary/model"]


async def test_retryable_error_advances_to_the_next_model() -> None:
    """A transient failure should be retried on the fallback model."""
    stub = _StubProvider(
        [
            ProviderResponseError("upstream 503", provider="stub", retryable=True, status_code=503),
            None,
        ]
    )
    provider = FallbackLLMProvider(stub, fallback_models=("backup/model",))

    response = await provider.generate(_request())

    assert response.content == "ok"
    assert stub.requested_models == ["primary/model", "backup/model"]


async def test_stream_stops_on_non_retryable_error() -> None:
    """The streaming path follows the same rule as generate."""
    stub = _StubProvider([_rejection()])
    provider = FallbackLLMProvider(stub, fallback_models=("backup/model",))

    with pytest.raises(ProviderResponseError):
        async for _chunk in provider.stream(_request()):
            pass

    assert stub.requested_models == ["primary/model"]

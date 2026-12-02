"""Model fallback wrapper with lightweight per-model circuit breaker cooldown."""

from __future__ import annotations

import threading
import time
from collections.abc import AsyncIterator, Callable, Sequence

from modules.model_gateway.base import LLMProvider
from modules.model_gateway.exceptions import (
    ModelGatewayError,
    ProviderAuthenticationError,
)
from modules.model_gateway.schemas import ModelRequest, ModelResponse, StreamChunk


class FallbackLLMProvider:
    """Try primary model then ordered fallback models on transient upstream failures.

    Authentication errors (401/403) fail fast without hammering fallbacks; retryable
    gateway/rate-limit/timeout/5xx errors place the failed model in a short cooldown
    and immediately try the next candidate model.
    """

    def __init__(
        self,
        primary: LLMProvider,
        *,
        fallback_models: Sequence[str] = (),
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._primary = primary
        self._fallback_models = tuple(m.strip() for m in fallback_models if m.strip())
        self._cooldown_seconds = max(0.0, cooldown_seconds)
        self._clock = clock or time.monotonic
        self._cooldowns: dict[str, float] = {}
        self._lock = threading.Lock()

    @property
    def provider_name(self) -> str:
        return self._primary.provider_name

    def _is_in_cooldown(self, model_key: str) -> bool:
        if self._cooldown_seconds <= 0.0:
            return False
        now = self._clock()
        with self._lock:
            until = self._cooldowns.get(model_key)
            if until is None:
                return False
            if until <= now:
                self._cooldowns.pop(model_key, None)
                return False
            return True

    def _trip_cooldown(self, model_key: str) -> None:
        if self._cooldown_seconds <= 0.0:
            return
        with self._lock:
            self._cooldowns[model_key] = self._clock() + self._cooldown_seconds

    def _candidate_models(self, requested: str | None) -> list[str | None]:
        candidates: list[str | None] = [requested]
        for fb in self._fallback_models:
            if fb != requested and fb not in candidates:
                candidates.append(fb)
        # Keep non-cooled candidates first; fall back to cooled ones only if all are tripped.
        healthy = [m for m in candidates if not self._is_in_cooldown(m or "__default__")]
        return healthy if healthy else candidates

    async def generate(self, request: ModelRequest) -> ModelResponse:
        last_exc: ModelGatewayError | None = None
        for candidate in self._candidate_models(request.model):
            req = request if candidate == request.model else request.model_copy(
                update={"model": candidate}
            )
            try:
                return await self._primary.generate(req)
            except ProviderAuthenticationError:
                raise
            except ModelGatewayError as exc:
                # A rejected model id or a malformed request will fail on every fallback too,
                # so only transient failures are worth another provider call.
                if not exc.retryable:
                    raise
                self._trip_cooldown(candidate or "__default__")
                last_exc = exc
        assert last_exc is not None
        raise last_exc

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamChunk]:
        last_exc: ModelGatewayError | None = None
        for candidate in self._candidate_models(request.model):
            req = request if candidate == request.model else request.model_copy(
                update={"model": candidate}
            )
            emitted_any = False
            try:
                async for chunk in self._primary.stream(req):
                    emitted_any = True
                    yield chunk
                return
            except ProviderAuthenticationError:
                raise
            except ModelGatewayError as exc:
                if emitted_any:
                    # Do not splice a different model mid-stream after partial text was yielded.
                    raise
                if not exc.retryable:
                    raise
                self._trip_cooldown(candidate or "__default__")
                last_exc = exc
        assert last_exc is not None
        raise last_exc

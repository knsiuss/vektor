"""Property proofs for the model-error and envelope fixes.

Every regression that reached a user is pinned here as an invariant over a whole input
space, not just the one string that happened to break:

- a status-marker prefix (valid or malformed) never survives into the displayed answer;
- parsing is idempotent, so a stored answer can be re-parsed safely;
- an upstream model rejection is only classified for 400/404 bodies that talk about a model;
- the fallback wrapper never retries a non-retryable failure.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Coroutine
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from modules.ai_runtime.envelope import parse_assistant_output
from modules.model_gateway.exceptions import ProviderResponseError
from modules.model_gateway.fallback import FallbackLLMProvider
from modules.model_gateway.openai_compatible import _MODEL_REJECTION_PHRASES, _rejects_model
from modules.model_gateway.schemas import (
    ChatMessage,
    ModelRequest,
    ModelResponse,
    StreamChunk,
    TokenUsage,
)

# Surrogates cannot be encoded, so keep them out of generated text.
_TEXT = st.text(min_size=1, max_size=120).filter(
    lambda value: not any(0xD800 <= ord(char) <= 0xDFFF for char in value)
)
_BODY = _TEXT.filter(
    lambda value: value.strip()
    and "<<" not in value
    and ">>" not in value
    # A bare JSON object is an envelope body, not prose that must survive verbatim.
    and not (value.strip().startswith("{") and value.strip().endswith("}"))
)
_NONBLANK = _TEXT.filter(lambda value: value.strip())
_PROSE = _BODY.filter(lambda value: "{" not in value and "}" not in value)
_MARKERS = st.sampled_from(
    [
        "<<status=answer>>",
        "<< status = answer >>",
        "<status=answer>>",
        "=answer>>",
        "<<status=unknown>>",
        "=unknown>>",
    ]
)
_LEAKS = ("status=", "=answer>>", "=unknown>>", "=clarify>>", "<<status")

def _request() -> ModelRequest:
    return ModelRequest(
        messages=[ChatMessage(role="user", content="ping")],
        model="primary/model",
    )


def _run(coroutine: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coroutine)


class _ScriptedProvider:
    """Replays one scripted failure, then answers with a fixed reply."""

    def __init__(self, failure: Exception | None) -> None:
        self._failure = failure
        self.requested_models: list[str | None] = []

    @property
    def provider_name(self) -> str:
        return "stub"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requested_models.append(request.model)
        if self._failure is not None:
            failure, self._failure = self._failure, None
            raise failure
        return ModelResponse(
            content="ok",
            provider=self.provider_name,
            model=request.model or "stub",
            usage=TokenUsage(),
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamChunk]:
        self.requested_models.append(request.model)
        if self._failure is not None:
            failure, self._failure = self._failure, None
            raise failure
        yield StreamChunk(delta="ok", model=request.model or "stub")


async def _drain(stream: AsyncIterator[StreamChunk]) -> list[StreamChunk]:
    return [chunk async for chunk in stream]


@settings(max_examples=80, deadline=None)
@given(marker=_MARKERS, body=_BODY)
def test_a_marker_prefix_never_reaches_the_answer(marker: str, body: str) -> None:
    envelope = parse_assistant_output(f"{marker}\n{body}")

    assert envelope.status in ("answer", "unknown", "clarify")
    for leak in _LEAKS:
        assert leak not in envelope.display_text.lower()
    assert body.strip() in envelope.display_text


@settings(max_examples=80, deadline=None)
@given(text=_BODY)
def test_parsing_is_idempotent(text: str) -> None:
    once = parse_assistant_output(text)

    assert parse_assistant_output(once.display_text).display_text == once.display_text


@settings(max_examples=60, deadline=None)
@given(
    prose=_PROSE,
    question=_NONBLANK,
    options=st.lists(_NONBLANK, min_size=1, max_size=6),
)
def test_a_trailing_clarify_json_never_leaks_into_the_answer(
    prose: str,
    question: str,
    options: list[str],
) -> None:
    payload = json.dumps({"question": question, "options": options})

    envelope = parse_assistant_output(f"{prose}\n\n{payload}")

    expected: list[str] = []
    for option in options:
        cleaned = option.strip()
        if cleaned and cleaned not in expected:
            expected.append(cleaned)

    assert envelope.status == "clarify"
    assert '"options"' not in envelope.display_text
    assert payload not in envelope.display_text
    assert envelope.options == expected[:4]


@settings(max_examples=40, deadline=None)
@given(prose=_BODY, value=st.integers(min_value=-10_000, max_value=10_000))
def test_a_plain_trailing_json_stays_answer_text(prose: str, value: int) -> None:
    payload = json.dumps({"retries": value, "timeout": value})

    envelope = parse_assistant_output(f"{prose}\n\n{payload}")

    assert envelope.status == "answer"
    assert payload in envelope.answer


@settings(max_examples=80, deadline=None)
@given(
    status_code=st.integers(min_value=100, max_value=599),
    detail=_TEXT,
)
def test_a_model_rejection_is_only_classified_for_client_errors(
    status_code: int,
    detail: str,
) -> None:
    flagged = _rejects_model(status_code, detail)

    if flagged:
        assert status_code in (400, 404)
        assert "model" in detail.lower()
    if "model" not in detail.lower():
        assert flagged is False
    if status_code >= 500:
        assert flagged is False


@settings(max_examples=40, deadline=None)
@given(
    phrase=st.sampled_from(_MODEL_REJECTION_PHRASES),
    model=_TEXT,
)
def test_known_model_rejection_phrases_are_recognized(phrase: str, model: str) -> None:
    assert _rejects_model(400, f"Model '{model}' {phrase}") is True
    assert _rejects_model(404, f"The model '{model}' {phrase}.") is True


@settings(max_examples=10, deadline=None)
@given(retryable=st.booleans())
def test_fallback_only_advances_on_retryable_failures(retryable: bool) -> None:
    failure = ProviderResponseError(
        "upstream failure",
        provider="stub",
        retryable=retryable,
        status_code=503 if retryable else 400,
    )
    stub = _ScriptedProvider(failure)
    provider = FallbackLLMProvider(stub, fallback_models=("backup/model",))

    if retryable:
        response = _run(provider.generate(_request()))
        assert response.content == "ok"
        assert stub.requested_models == ["primary/model", "backup/model"]
    else:
        with pytest.raises(ProviderResponseError):
            _run(provider.generate(_request()))
        assert stub.requested_models == ["primary/model"]


@settings(max_examples=10, deadline=None)
@given(retryable=st.booleans())
def test_streaming_fallback_uses_the_same_rule(retryable: bool) -> None:
    failure = ProviderResponseError(
        "upstream failure",
        provider="stub",
        retryable=retryable,
        status_code=503 if retryable else 400,
    )
    stub = _ScriptedProvider(failure)
    provider = FallbackLLMProvider(stub, fallback_models=("backup/model",))

    if retryable:
        chunks = _run(_drain(provider.stream(_request())))
        assert "".join(chunk.delta for chunk in chunks) == "ok"
        assert stub.requested_models == ["primary/model", "backup/model"]
    else:
        with pytest.raises(ProviderResponseError):
            _run(_drain(provider.stream(_request())))
        assert stub.requested_models == ["primary/model"]
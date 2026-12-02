"""Parse the assistant's structured reply envelope: answer, clarify, or unknown.

The model is asked to lead with a ``<<status=...>>`` marker. Everything after the marker is
either plain answer text or a small JSON object for clarify/unknown. Parsing is deliberately
forgiving: a malformed envelope must never cost the user their answer.
"""

from __future__ import annotations

import json
import re
from typing import Literal, cast

from pydantic import BaseModel, Field

Status = Literal["answer", "clarify", "unknown"]

STATUS_MARKER = re.compile(r"<<\s*status\s*=\s*([a-zA-Z]+)\s*>>", re.IGNORECASE)
# Some models echo the marker with a missing or extra bracket (Mistral answered "=answer>>").
# Only a marker-shaped prefix is dropped, so ordinary prose is never touched.
_MALFORMED_MARKER = re.compile(
    r"^\s*[=<]+\s*(?:status\s*[=:]\s*)?(answer|clarify|unknown)\s*>{1,2}[ \t]*\n?",
    re.IGNORECASE,
)
_FENCE = re.compile(r"^\s*```(?:json)?\s*([\s\S]*?)\s*```\s*$", re.IGNORECASE)
# A model sometimes appends the clarify JSON without the status marker (a Mistral reply
# ended with {"question": ..., "options": [...]}). Match one object at the very end.
_TRAILING_JSON = re.compile(r"(?:\A|\n)\s*(\{[\s\S]*\})\s*\Z")
_FENCED_BLOCK = re.compile(r"```[\s\S]*?```")
MAX_OPTIONS = 4


class EvidenceRef(BaseModel):
    """Pointer to something the answer relied on, never free-text evidence."""

    kind: Literal["citation", "tool", "db"] = "citation"
    index: int | None = None
    label: str | None = None


class AssistantEnvelope(BaseModel):
    """Normalized assistant turn returned by the runtime and persisted with the message."""

    status: Status = "answer"
    answer: str = ""
    clarifying_question: str | None = None
    options: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)

    @property
    def display_text(self) -> str:
        """Text a client should show when it does not understand `status`."""
        if self.status == "clarify":
            return self.clarifying_question or self.answer
        return self.answer


def parse_assistant_output(raw: str) -> AssistantEnvelope:
    """Turn model output into a normalized envelope, tolerating broken formatting.

    The marker is honoured anywhere in the text, not only at the start: a model that runs a
    tool first may answer ``"Let me check. <<status=clarify>> ..."``. Any remaining markers are
    stripped so they can never reach the reader or the stored history.
    """
    text = (raw or "").strip()
    if not text:
        return AssistantEnvelope(status="answer", answer="")

    working = text
    status = "answer"
    explicit_status = False
    # A model quoting a marker inside a code fence (a runbook example, say) has not
    # changed the turn's status; only markers in prose count.
    match = STATUS_MARKER.search(_mask_fenced(working))
    if match:
        status = match.group(1).lower()
        working = working[match.end() :]
        explicit_status = True
    else:
        malformed = _MALFORMED_MARKER.match(working)
        if malformed:
            status = malformed.group(1).lower()
            working = working[malformed.end() :]
            explicit_status = True

    body = strip_status_markers(working).strip()
    payload = _as_object(body)
    if payload is not None:
        # A bare JSON object may carry its own status when the marker was missing.
        payload_status = payload.get("status")
        if not match and isinstance(payload_status, str):
            status = payload_status.lower()
        return _normalize(status, payload)

    # An explicit answer/unknown marker wins. Otherwise a trailing clarify JSON is honoured,
    # and a clarify marker may still need its options merged from that JSON.
    if not explicit_status or status == "clarify":
        split = _split_trailing_envelope(body)
        if split is not None:
            prose, payload = split
            payload.setdefault("question", prose)
            return _normalize("clarify", payload)

    return _normalize(status, {"answer": body})


def _split_trailing_envelope(body: str) -> tuple[str, dict[str, object]] | None:
    """Split prose from a clarify JSON block the model appended without a marker."""
    match = _TRAILING_JSON.search(body)
    if match is None:
        return None
    try:
        payload = json.loads(match.group(1))
    except ValueError:
        payload = _salvage_clarify(match.group(1))
    # Require a question key: an answer that merely ends with a JSON example must survive.
    if not isinstance(payload, dict) or not (
        "question" in payload or "clarifying_question" in payload
    ):
        return None
    return body[: match.start()].strip(), payload


_SALVAGE_QUESTION = re.compile(
    r'"(?:question|clarifying_question)"\s*:\s*"(.*?)"\s*,\s*"options"\s*:',
    re.DOTALL,
)
_SALVAGE_OPTIONS = re.compile(r'"options"\s*:\s*\[(.*?)\]', re.DOTALL)
_SALVAGE_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')


def _salvage_clarify(blob: str) -> dict[str, object] | None:
    """Recover a clarify payload whose string values contain unescaped quotes.

    Models routinely write ``"question": "Maksud "naik sepeda" ini?"``, which is invalid
    JSON. The question is whatever sits between the key and the options key, so it can be
    recovered without guessing at every quote.
    """
    question = _SALVAGE_QUESTION.search(blob)
    if question is None:
        return None
    payload: dict[str, object] = {"question": question.group(1).replace('\\"', '"')}
    options = _SALVAGE_OPTIONS.search(blob)
    if options is not None:
        payload["options"] = [
            value.replace('\\"', '"') for value in _SALVAGE_STRING.findall(options.group(1))
        ]
    return payload


def _mask_fenced(text: str) -> str:
    """Blank fenced code, preserving offsets, so quoted markers stay inert."""
    return _FENCED_BLOCK.sub(lambda match: " " * (match.end() - match.start()), text)


def strip_status_markers(text: str) -> str:
    """Remove any status marker from text bound for a reader or the database."""
    return STATUS_MARKER.sub("", text)


def _as_object(body: str) -> dict[str, object] | None:
    """Accept a bare JSON object or one wrapped in a markdown fence."""
    candidate = body
    fence = _FENCE.match(body)
    if fence:
        candidate = fence.group(1).strip()
    if not candidate.startswith("{"):
        return None
    try:
        parsed = json.loads(candidate)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _normalize(marker_status: str, payload: dict[str, object]) -> AssistantEnvelope:
    status = marker_status if marker_status in ("answer", "clarify", "unknown") else "answer"
    answer = _text(payload.get("answer"))
    question = _text(payload.get("clarifying_question")) or _text(payload.get("question"))
    options = _options(payload.get("options"))
    evidence = _evidence(payload.get("evidence"))

    if status == "clarify":
        # A clarification without a question is not usable; fall back to whatever text came.
        if not question:
            question = answer
        if not question:
            return AssistantEnvelope(status="unknown", answer="", evidence=evidence)
        return AssistantEnvelope(
            status="clarify",
            answer="",
            clarifying_question=_single_sentence(question),
            options=options[:MAX_OPTIONS],
            evidence=evidence,
        )

    if status == "unknown":
        return AssistantEnvelope(status="unknown", answer=answer, evidence=evidence)

    return AssistantEnvelope(status="answer", answer=answer or question, evidence=evidence)


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _options(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    seen: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        option = item.strip()
        if option and option not in seen:
            seen.append(option)
    return seen[:MAX_OPTIONS]


def _evidence(value: object) -> list[EvidenceRef]:
    if not isinstance(value, list):
        return []
    refs: list[EvidenceRef] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        raw_kind = item.get("kind")
        kind: Literal["citation", "tool", "db"] = (
            cast(Literal["citation", "tool", "db"], raw_kind)
            if raw_kind in ("citation", "tool", "db")
            else "citation"
        )
        index = item.get("index")
        refs.append(
            EvidenceRef(
                kind=kind,
                index=index if isinstance(index, int) and index >= 0 else None,
                label=_text(item.get("label")) or None,
            )
        )
    return refs


def _single_sentence(question: str) -> str:
    """Keep one question mark of text: extra sentences are dropped, not merged."""
    parts = re.split(r"(?<=[?])\s+", question.strip(), maxsplit=1)
    return parts[0].strip()

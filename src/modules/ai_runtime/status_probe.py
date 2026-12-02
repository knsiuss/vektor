"""Streaming status-marker probe that agrees with ``parse_assistant_output``."""

from __future__ import annotations

import re

from modules.ai_runtime.envelope import STATUS_MARKER, strip_status_markers

_KNOWN_STATUSES = frozenset({"answer", "clarify", "unknown"})


class _StatusProbe:
    """Hold back only what could still be a status marker, so normal text streams at once.

    Tracks fenced code blocks (`` ``` ``) so quoted markers inside code examples stay inert
    and streaming status always agrees with ``parse_assistant_output``.
    """

    _LIMIT = 64
    _MARKER_START = "<<status="

    def __init__(self) -> None:
        self._buffer = ""
        self.resolved = False
        self.status = "answer"
        self.buffered = False
        self._marker_seen = False
        self._in_fence = False

    def feed(self, text: str) -> tuple[str, str | None]:
        """Return (text safe to emit, status if it just resolved)."""
        if self.resolved and "<" not in text and "`" not in text and not self._buffer:
            return text, None

        self._buffer += text
        emitted: list[str] = []
        just_resolved: str | None = None

        while True:
            fence_pos = self._buffer.find("```")
            match = STATUS_MARKER.search(self._buffer)
            if fence_pos >= 0 and (match is None or fence_pos < match.start()):
                if not self.resolved and self._buffer[:fence_pos].strip():
                    self.resolved = True
                    self.status = "answer"
                    just_resolved = just_resolved or "answer"
                emitted.append(self._buffer[: fence_pos + 3])
                self._buffer = self._buffer[fence_pos + 3 :]
                self._in_fence = not self._in_fence
                continue
            if match is None:
                break
            if not self._in_fence and not self._marker_seen:
                self._marker_seen = True
                self.resolved = True
                matched = match.group(1).lower()
                self.status = matched if matched in _KNOWN_STATUSES else "answer"
                just_resolved = self.status
                rest = self._buffer[match.end() :]
                self.buffered = self.status != "answer" or rest.lstrip().startswith("{")
            emitted.append(self._buffer[: match.start()])
            self._buffer = self._buffer[match.end() :]

        if self.resolved or self._in_fence:
            held = min(_marker_tail_start(self._buffer), _fence_tail_start(self._buffer))
            emitted.append(self._buffer[:held])
            self._buffer = self._buffer[held:]
            return "".join(emitted), just_resolved

        stripped = self._buffer.lstrip()
        if not stripped:
            return "".join(emitted), just_resolved
        if self._could_be_marker(stripped) or stripped in ("`", "``"):
            return "".join(emitted), just_resolved
        self.resolved = True
        self.status = "answer"
        held = min(_marker_tail_start(self._buffer), _fence_tail_start(self._buffer))
        emitted.append(self._buffer[:held])
        self._buffer = self._buffer[held:]
        return "".join(emitted), "answer"

    def flush(self) -> str:
        """Release anything still held when the stream ends without a resolution."""
        rest = strip_status_markers(self._buffer)
        self._buffer = ""
        self.resolved = True
        return rest

    def _could_be_marker(self, text: str) -> bool:
        if len(text) > self._LIMIT:
            return False
        compact = re.sub(r"\s+", "", text).lower()
        if ">>" in compact:
            return False
        return self._MARKER_START.startswith(compact) or compact.startswith(self._MARKER_START)


def _marker_tail_start(text: str) -> int:
    """Index from which `text` must be held back because a marker may still complete."""
    head = _StatusProbe._MARKER_START
    position = text.find("<")
    while position >= 0:
        tail = text[position:]
        if ">>" not in tail and len(tail) <= _StatusProbe._LIMIT:
            compact = re.sub(r"\s+", "", tail).lower()
            if head.startswith(compact) or compact.startswith(head):
                return position
        position = text.find("<", position + 1)
    return len(text)


def _fence_tail_start(text: str) -> int:
    """Hold back up to two trailing backticks in case a ``` fence is split across chunks."""
    if text.endswith("``"):
        return len(text) - 2
    if text.endswith("`"):
        return len(text) - 1
    return len(text)

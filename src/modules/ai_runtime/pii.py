import re
from dataclasses import dataclass

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Credentials first: a secret that also looks like a number must not be half-masked by
    # a broader pattern applied before it.
    ("SECRET", re.compile(r"\b(?:sk|rk|pk|gsk|ghp|gho|xox[baprs])[-_][A-Za-z0-9_-]{12,}\b")),
    ("GOOGLEKEY", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("AWSKEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("CARD", re.compile(r"\b(?:\d{4}[-\s]){3}\d{4}\b")),
    ("NIK", re.compile(r"\b\d{16}\b")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+62|62|08)\d{8,12}\b")),
)


@dataclass(frozen=True)
class RedactionResult:
    sanitized: str
    mapping: dict[str, str]


class PIIScrubber:
    """Deterministic PII masker applied before sending user text to external LLMs."""

    def redact(self, text: str) -> RedactionResult:
        mapping: dict[str, str] = {}
        counters: dict[str, int] = {}
        sanitized = text

        for label, pattern in _PATTERNS:
            def _replace(match: re.Match[str], lbl: str = label) -> str:
                raw = match.group(0)
                idx = counters.get(lbl, 0) + 1
                token = f"[REDACTED_{lbl}_{idx}]"
                while token in text or token in mapping:
                    idx += 1
                    token = f"[REDACTED_{lbl}_{idx}]"
                counters[lbl] = idx
                mapping[token] = raw
                return token

            sanitized = pattern.sub(_replace, sanitized)

        return RedactionResult(sanitized=sanitized, mapping=mapping)

    def restore(self, text: str, mapping: dict[str, str]) -> str:
        restored = text
        for token, raw in mapping.items():
            restored = restored.replace(token, raw)
        return restored

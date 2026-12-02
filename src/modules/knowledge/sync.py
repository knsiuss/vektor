import re

_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


def extract_plain_text(html_or_text: str) -> str:
    """Strip HTML tags and normalize whitespace for clean KB indexing."""
    without_scripts = re.sub(
        r"<(script|style)[^>]*>.*?</\1>", " ", html_or_text, flags=re.IGNORECASE | re.DOTALL
    )
    stripped = _TAG_RE.sub(" ", without_scripts)
    return _SPACE_RE.sub(" ", stripped).strip()

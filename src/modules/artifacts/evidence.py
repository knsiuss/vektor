def truncate_source_snippet(raw: str, max_chars: int = 2000) -> str:
    """Truncate raw evidence data for safe display in the UI."""
    if len(raw) <= max_chars:
        return raw
    return raw[:max_chars] + "\n... [truncated]"

from api.routers.artifacts import truncate_source_snippet


def test_truncate_source_snippet() -> None:
    assert truncate_source_snippet("abc", max_chars=5) == "abc"
    assert truncate_source_snippet("abcdef", max_chars=3).endswith("... [truncated]")

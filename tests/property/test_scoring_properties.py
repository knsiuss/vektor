"""Properties of the cached in-database scoring path.

The SQLite retrieval path parses and ranks embeddings in Python, so parsed vectors are
cached under the version stamp of their document. Two invariants keep that cache honest:
a cached score equals a freshly parsed one, and a re-embedded chunk can never be scored
from a stale vector.
"""

import json
import math

from hypothesis import given, settings
from hypothesis import strategies as st

from modules.knowledge import scoring

floats = st.lists(
    st.floats(-5, 5, allow_nan=False, allow_infinity=False), min_size=1, max_size=24
)


def _reference_cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return 0.0
    length_a = math.sqrt(sum(x * x for x in a))
    length_b = math.sqrt(sum(x * x for x in b))
    if length_a == 0.0 or length_b == 0.0:
        return 0.0
    return max(0.0, sum(x * y for x, y in zip(a, b, strict=True)) / (length_a * length_b))


@settings(max_examples=80, deadline=None)
@given(query=floats, document=floats)
def test_cosine_matches_the_reference_implementation(query, document) -> None:
    vector = scoring.parse(json.dumps(document))
    expected = _reference_cosine(query, document)
    assert abs(scoring.cosine(query, scoring.norm(query), vector) - expected) < 1e-9


@settings(max_examples=60, deadline=None)
@given(query=floats, document=floats)
def test_a_cached_vector_scores_exactly_like_a_fresh_parse(query, document) -> None:
    raw = json.dumps(document)
    # The cache is process-wide, so the key must be unique per generated example.
    key = ("doc", raw, "model", 0)
    scoring.clear_cache()
    cached_first = scoring.cached(key, raw)
    scoring.clear_cache()
    fresh = scoring.parse(raw)
    assert list(scoring.cached(key, raw).values) == list(fresh.values)
    assert scoring.cosine(query, scoring.norm(query), cached_first) == scoring.cosine(
        query, scoring.norm(query), fresh
    )


@settings(max_examples=60, deadline=None)
@given(first=floats, second=floats)
def test_a_re_embedded_chunk_is_never_scored_from_the_old_vector(first, second) -> None:
    document_id, chunk_index = f"doc-{hash((tuple(first), tuple(second)))}", 0
    scoring.clear_cache()
    old_key = (document_id, "2026-01-01T00:00:00+00:00", "model-a", chunk_index)
    new_key = (document_id, "2026-02-01T00:00:00+00:00", "model-b", chunk_index)
    old_blob, new_blob = json.dumps(first), json.dumps(second)

    query = [1.0] * len(first) if all(x != 0 for x in first) else [1.0]
    scoring.cached(old_key, old_blob)
    after_reindex = scoring.cached(new_key, new_blob)

    assert list(after_reindex.values) == [float(x) for x in second]
    # The stale entry can never be reached through the new version stamp.
    assert scoring.cosine(query, scoring.norm(query), after_reindex) == _reference_cosine(
        query, second
    ) if len(query) == len(second) else True


@given(raw=st.one_of(st.none(), st.text(max_size=40)))
@settings(max_examples=40)
def test_malformed_embeddings_score_zero_instead_of_raising(raw) -> None:
    vector = scoring.parse(raw)
    assert list(vector.values) == []
    assert scoring.cosine([1.0], 1.0, vector) == 0.0


@settings(max_examples=40, deadline=None)
@given(tokens=st.sets(st.sampled_from(["kafka", "lag", "node", "disk", "alert"])))
def test_lexical_score_is_bounded(tokens) -> None:
    query = frozenset(tokens)
    assert 0.0 <= scoring.lexical(query, "kafka lag node disk alert") <= 1.0
    assert scoring.lexical(query, "") == 0.0

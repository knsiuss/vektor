"""Weighted chunk ranking for the dialect that has no vector operators.

Postgres ranks with ``ts_rank_cd`` and ``<=>``; SQLite cannot, so the SQLite
path scores chunks in Python. Parsing 1536-float JSON blobs dominated query
time, so parsed vectors and their norms are cached under the version stamp of
the document they belong to. ``KnowledgeDocument.last_synced_at`` is rewritten
by every re-embed, which makes it the invalidation key for
``KnowledgeChunk.embedding_json``.
"""

import json
import math
import re
from array import array
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from operator import mul

SEMANTIC_WEIGHT = 0.75
LEXICAL_WEIGHT = 0.25

_TOKEN_RE = re.compile(r"[a-z0-9_]+")

# ~12 KB per 1536-dimension vector, so this caps the cache near 25 MB.
_MAX_CACHED_VECTORS = 2048

CacheKey = tuple[str, str, str, int]


@dataclass(frozen=True, slots=True)
class Vector:
    """A parsed embedding plus the norm the cosine denominator needs."""

    values: array[float]
    norm: float


_EMPTY = Vector(array("d"), 0.0)
_cache: OrderedDict[CacheKey, Vector] = OrderedDict()


def tokens(text: str) -> frozenset[str]:
    """Lowercase word tokens used by both sides of the lexical score."""
    return frozenset(_TOKEN_RE.findall(text.lower()))


def norm(values: Sequence[float]) -> float:
    """Euclidean length, computed the way the vectorised path computes it."""
    if not values:
        return 0.0
    return math.sqrt(sum(map(mul, values, values)))


def parse(raw_json: str | None) -> Vector:
    """Parse a stored embedding, tolerating rows written before normalisation."""
    if not raw_json:
        return _EMPTY
    try:
        parsed = json.loads(raw_json)
    except ValueError:
        return _EMPTY
    if not isinstance(parsed, list) or not parsed:
        return _EMPTY
    values = array("d", (float(value) for value in parsed))
    return Vector(values, norm(values))


def cached(key: CacheKey, raw_json: str | None) -> Vector:
    """Return the cached vector for this chunk, re-parsing when it changed."""
    hit = _cache.get(key)
    if hit is not None:
        _cache.move_to_end(key)
        return hit
    vector = parse(raw_json)
    if len(vector.values) > 0:
        _cache[key] = vector
        while len(_cache) > _MAX_CACHED_VECTORS:
            _cache.popitem(last=False)
    return vector


def cosine(query: Sequence[float], query_norm: float, vector: Vector) -> float:
    """Cosine similarity clamped at zero, matching the SQL ``GREATEST(0.0, ...)``."""
    if query_norm == 0.0 or vector.norm == 0.0 or len(query) != len(vector.values):
        return 0.0
    dot = float(sum(map(mul, query, vector.values)))
    return max(0.0, dot / (query_norm * vector.norm))


def lexical(query_tokens: frozenset[str], content: str) -> float:
    """Share of the query's tokens that the chunk repeats."""
    if not query_tokens:
        return 0.0
    content_tokens = tokens(content)
    if not content_tokens:
        return 0.0
    return len(query_tokens & content_tokens) / len(query_tokens)


def combined(semantic: float, lexical_score: float) -> float:
    """The blend both search paths rank by."""
    return round((SEMANTIC_WEIGHT * semantic) + (LEXICAL_WEIGHT * lexical_score), 4)


def best_possible(semantic: float) -> float:
    """Upper bound of the blend for a chunk, used to skip hopeless chunks."""
    return combined(semantic, 1.0)


def clear_cache() -> None:
    """Drop cached vectors; used when the embedding model changes underneath."""
    _cache.clear()

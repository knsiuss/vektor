"""Properties of knowledge chunking.

`chunk_text` promises chunks that fit the configured budget; the shipped code added the
"[Doc: ... | Section: ...]" prefix *after* windowing, so a long title silently produced
chunks larger than the budget (audit pass 1, invariant I20), and an overlap at or above
the chunk size collapsed the window to a one-character step.
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from modules.knowledge.chunker import chunk_text

words = st.text(alphabet="abcdefghij ", min_size=1, max_size=400)
title = st.text(alphabet="abcdefghij -", max_size=120)


@settings(max_examples=80, deadline=None)
@given(text=words, document_title=title, chunk_size=st.integers(50, 400))
def test_every_chunk_fits_the_budget_prefix_included(text, document_title, chunk_size) -> None:
    chunks = chunk_text(text, document_title=document_title, chunk_size=chunk_size, overlap=20)
    for chunk in chunks:
        assert len(chunk) <= chunk_size, (len(chunk), chunk_size, chunk[:60])


@settings(max_examples=80, deadline=None)
@given(
    text=words,
    document_title=title,
    chunk_size=st.integers(60, 400),
    overlap=st.integers(0, 2000),
)
def test_overlap_larger_than_the_window_cannot_explode_the_chunk_count(
    text, document_title, chunk_size, overlap
) -> None:
    chunks = chunk_text(
        text, document_title=document_title, chunk_size=chunk_size, overlap=overlap
    )
    # A sliding window with step 1 would emit one chunk per character.
    assert len(chunks) <= max(1, len(text) // 2) + 2


@settings(max_examples=60, deadline=None)
@given(text=words, chunk_size=st.integers(50, 300))
def test_chunking_loses_no_text(text, chunk_size) -> None:
    chunks = chunk_text(text, chunk_size=chunk_size, overlap=0)
    concatenated = "".join(chunks).replace(" ", "").replace("\n", "")
    expected = "".join(text.split())
    assert concatenated == expected


@settings(max_examples=30, deadline=None)
@given(text=st.just(""), document_title=title)
def test_empty_document_produces_no_chunks(text, document_title) -> None:
    assert chunk_text(text, document_title=document_title) == []

"""Properties of the retrieval ranking pipeline.

`rerank_chunks` ranked candidates by a rerank score it then discarded, while
`_prune_and_merge_chunks` filtered and re-sorted on the stale stage-1 `score`
(audit pass 2, counterexamples R1/R2). The result was a list that was not ordered by the
score it reported, and a reranker winner that pruning could throw away - so the model
answered from a document the reranker had rejected.
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from modules.ai_runtime.reranker import rerank_chunks
from modules.ai_runtime.retriever import _prune_and_merge_chunks
from modules.knowledge.schemas import RetrievedChunk

query = st.sampled_from(
    [
        "run kubectl rollout restart on payments-api",
        "why is the kafka consumer lag alert firing",
        "GDPR retention policy for customer invoices",
    ]
)
bodies = st.sampled_from(
    [
        "Run kubectl rollout restart on payments-api to clear ORA-03113.",
        "Hari libur nasional dan kalender cuti kantor pusat.",
        "Kafka consumer lag spikes when the replica falls behind; check offset commits.",
        "The holiday calendar is published every January.",
    ]
)
chunk_st = st.builds(
    RetrievedChunk,
    document_id=st.sampled_from(["d1", "d2", "d3"]),
    document_title=st.sampled_from(["payments runbook", "office handbook", "kafka guide"]),
    chunk_index=st.integers(0, 5),
    content=bodies,
    semantic_score=st.floats(0, 1),
    lexical_score=st.floats(0, 1),
    score=st.floats(0, 1),
)


@settings(max_examples=60, deadline=None)
@given(candidates=st.lists(chunk_st, min_size=1, max_size=6), q=query)
def test_reported_scores_are_monotone_with_the_returned_order(candidates, q) -> None:
    ranked = rerank_chunks(q, candidates, top_k=len(candidates))
    scores = [chunk.score for chunk in ranked]
    assert scores == sorted(scores, reverse=True)


@settings(max_examples=60, deadline=None)
@given(
    candidates=st.lists(chunk_st, min_size=1, max_size=6),
    q=query,
    ratio=st.floats(0.0, 1.0),
)
def test_pruning_never_discards_the_reranker_winner(candidates, q, ratio) -> None:
    ranked = rerank_chunks(q, candidates, top_k=len(candidates))
    pruned = _prune_and_merge_chunks(ranked, relative_ratio=ratio, max_tokens=100_000)
    assert pruned, "pruning must keep at least one chunk"
    # The winner is the highest-scoring chunk; pruning must not drop it.
    assert pruned[0].score == max(chunk.score for chunk in ranked)


@settings(max_examples=60, deadline=None)
@given(
    candidates=st.lists(chunk_st, min_size=1, max_size=6),
    q=query,
    max_tokens=st.integers(1, 400),
)
def test_context_budget_bounds_the_pruned_output(candidates, q, max_tokens) -> None:
    ranked = rerank_chunks(q, candidates, top_k=len(candidates))
    pruned = _prune_and_merge_chunks(ranked, relative_ratio=0.6, max_tokens=max_tokens)
    total = sum(max(1, len(chunk.content) // 4) for chunk in pruned)
    assert len(pruned) == 1 or total <= max_tokens

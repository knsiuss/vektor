"""Properties of the grounding report and the answer-history budget.

Both encode defects fixed in 62b4ee3: web citations were counted as documents (so every
web-grounded answer warned "context without citations"), and the replay window was
computed on a slice taken before the role filter.
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from modules.ai_runtime.grounding import verify_grounding
from modules.conversations.context import REPLAYABLE_ROLES, select_budgeted_history
from modules.conversations.models import ConversationMessage
from modules.knowledge.schemas import RetrievedChunk

kind = st.sampled_from(["document", "web"])
citation = st.builds(
    RetrievedChunk,
    document_id=st.just("d1"),
    document_title=st.just("runbook"),
    chunk_index=st.integers(0, 3),
    content=st.just("Run kubectl rollout restart on payments-api."),
    semantic_score=st.just(0.5),
    lexical_score=st.just(0.5),
    score=st.just(0.5),
    kind=kind,
)


@settings(max_examples=80, deadline=None)
@given(citations=st.lists(citation, max_size=4))
def test_web_only_context_never_warns_about_missing_citations(citations) -> None:
    report = verify_grounding("A plain answer with no markers.", citations)
    if all(chunk.kind == "web" for chunk in citations):
        assert report.has_context_without_citations is False


@settings(max_examples=80, deadline=None)
@given(
    documents=st.lists(citation, min_size=1, max_size=3),
    cited=st.integers(1, 3),
)
def test_a_document_without_any_citation_is_flagged(documents, cited) -> None:
    docs = [chunk.model_copy(update={"kind": "document"}) for chunk in documents]
    report = verify_grounding(f"Answer citing [{cited}].", docs)
    expected = not 1 <= cited <= len(docs)
    assert report.has_context_without_citations is expected


def _message(role: str, content: str, index: int) -> ConversationMessage:
    return ConversationMessage(
        id=f"m{index}",
        conversation_id="c1",
        role=role,
        content=content,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
    )


roles = st.sampled_from([*REPLAYABLE_ROLES, "tool"])
message = st.builds(
    _message,
    role=roles,
    content=st.text(max_size=120),
    index=st.integers(0, 40),
)


@settings(max_examples=80, deadline=None)
@given(
    history=st.lists(message, max_size=12),
    max_messages=st.integers(0, 10),
    max_tokens=st.integers(1, 200),
)
def test_budgeted_history_is_an_ordered_subsequence_of_replayable_turns(
    history, max_messages, max_tokens
) -> None:
    selected = select_budgeted_history(history, max_messages=max_messages, max_tokens=max_tokens)

    replayable = [item for item in history if item.role in REPLAYABLE_ROLES]
    positions = [replayable.index(item) for item in selected]
    assert positions == sorted(positions), "chronological order must be preserved"
    assert all(item.role in REPLAYABLE_ROLES for item in selected)
    if max_messages == 0:
        assert selected == []
    elif replayable:
        # Trailing non-replayable tool messages must never hide earlier replayable turns.
        assert len(selected) >= 1
        assert selected[-1] is replayable[-1]
    # One oversized newest message is deliberately kept so a turn is never empty.
    assert len(selected) <= max(1, max_messages)

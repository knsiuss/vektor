"""Properties of the reply envelope and the streaming status probe.

Each property below is a defect this repository has shipped and fixed at least once
(commits 2e05065, adfa92a, 62b4ee3) or one the audits found still live: a marker that
reached the reader, a quoted marker that flipped the turn's status, and the streaming
probe disagreeing with the non-streaming parser about the same text.
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from modules.ai_runtime.envelope import parse_assistant_output, strip_status_markers
from modules.ai_runtime.service import _StatusProbe

MARKERS = [
    "<<status=answer>>",
    "<<status=clarify>>",
    "<<status=unknown>>",
    "<< STATUS = CLARIFY >>",
    "<<status=Banana>>",
]
marker = st.sampled_from(MARKERS)
prose = st.text(alphabet="abcdefghij ?!.\n", max_size=40)


def _drive_probe(text: str) -> tuple[str, _StatusProbe]:
    """Feed text to the probe the way the stream loop does, char by char."""
    probe = _StatusProbe()
    emitted = ""
    for char in text:
        chunk, _status = probe.feed(char)
        if not probe.buffered:
            emitted += chunk
    emitted += probe.flush()
    return emitted, probe


@given(prefix=prose, mark=marker, suffix=prose)
def test_marker_is_honoured_anywhere_and_never_reaches_the_reader(prefix, mark, suffix) -> None:
    envelope = parse_assistant_output(f"{prefix}{mark}{suffix}")
    expected = mark.split("=")[1].rstrip("> ").strip().lower()
    if expected not in {"answer", "clarify", "unknown"}:
        expected = "answer"
    # A clarification with no question is not usable, so "clarify" may degrade to "unknown".
    allowed = {"clarify", "unknown"} if expected == "clarify" else {expected}
    assert envelope.status in allowed
    assert "status=" not in envelope.display_text.lower()


@given(lead=st.text(alphabet=" \t\n", max_size=4), mark=marker, tail=prose)
def test_streamed_deltas_never_carry_a_marker(lead, mark, tail) -> None:
    emitted, probe = _drive_probe(f"{lead}{mark}{tail}")
    assert "status=" not in emitted.lower()
    assert probe.resolved


@given(prefix=prose, mark=marker, suffix=prose)
def test_probe_and_parser_agree_on_the_status(prefix, mark, suffix) -> None:
    raw = f"{prefix}{mark}{suffix}"
    _emitted, probe = _drive_probe(raw)
    parsed = parse_assistant_output(raw).status
    # The probe reports the marker; the parser is allowed to downgrade a questionless
    # clarification to "unknown".
    assert probe.status == parsed or (probe.status == "clarify" and parsed == "unknown")


@given(body=prose, mark=marker)
def test_fenced_marker_is_inert_for_both_parser_and_streaming_probe(body, mark) -> None:
    raw = f"Here is the runbook:\n\n```\n{body}{mark}\n```\nDone."
    envelope = parse_assistant_output(raw)
    emitted, probe = _drive_probe(raw)
    assert envelope.status == "answer"
    assert probe.status == "answer"
    assert envelope.answer.startswith("Here is the runbook:")
    assert "status=" not in emitted.lower()


@settings(max_examples=40)
@given(raw=st.text(max_size=80))
def test_parser_never_raises_and_never_leaks(raw) -> None:
    envelope = parse_assistant_output(raw)
    assert envelope.status in {"answer", "clarify", "unknown"}
    assert strip_status_markers(envelope.display_text) == envelope.display_text

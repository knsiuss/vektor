"""Properties of the OAuth login state.

The state is signed, single-use-by-expiry, and carries the origin that started the flow.
Commit 69e4c2c added the origin half; the freshness check stayed one-sided, so a state
issued in the future validated forever (audit counterexample C3).
"""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from modules.identity.oauth import STATE_TTL_SECONDS, OAuthError, sign_state, verify_state

SECRET = "property-secret"
origin = st.sampled_from(["http://localhost:3000", "https://app.example", ""])
issued = st.floats(0, 10**9, allow_nan=False, allow_infinity=False)


@settings(max_examples=60, deadline=None)
@given(o=origin, moment=issued, age=st.floats(0, STATE_TTL_SECONDS))
def test_a_fresh_state_round_trips_with_its_origin(o, moment, age) -> None:
    state = sign_state("google", SECRET, origin=o, now=moment)
    payload = verify_state(state, "google", SECRET, now=moment + age)
    assert payload["o"] == o
    assert payload["p"] == "google"


@settings(max_examples=60, deadline=None)
@given(moment=issued, age=st.floats(STATE_TTL_SECONDS + 1, 10**7))
def test_a_stale_state_is_rejected(moment, age) -> None:
    state = sign_state("google", SECRET, origin="https://app.example", now=moment)
    with pytest.raises(OAuthError):
        verify_state(state, "google", SECRET, now=moment + age)


@settings(max_examples=60, deadline=None)
@given(moment=st.floats(10**6, 10**9), skew=st.floats(STATE_TTL_SECONDS + 1, 10**7))
def test_a_state_issued_in_the_future_is_rejected(moment, skew) -> None:
    """Clock skew must not mint a state that never expires."""
    state = sign_state("google", SECRET, origin="https://app.example", now=moment)
    with pytest.raises(OAuthError):
        verify_state(state, "google", SECRET, now=moment - skew)


@settings(max_examples=40, deadline=None)
@given(other_secret=st.text(min_size=1, max_size=20))
def test_a_state_signed_with_another_secret_is_rejected(other_secret) -> None:
    if other_secret == SECRET:
        return
    state = sign_state("google", other_secret, origin="https://app.example", now=1000.0)
    with pytest.raises(OAuthError):
        verify_state(state, "google", SECRET, now=1000.0)


@settings(max_examples=40, deadline=None)
@given(provider=st.sampled_from(["google", "github"]))
def test_a_state_from_another_provider_is_rejected(provider) -> None:
    other = "github" if provider == "google" else "google"
    state = sign_state(provider, SECRET, origin="https://app.example", now=1000.0)
    with pytest.raises(OAuthError):
        verify_state(state, other, SECRET, now=1000.0)

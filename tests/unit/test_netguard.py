"""One egress policy: what may be reached, and what the socket actually connects to.

Before this module existed, `tools/web.py` and `llm_gateway/ssrf.py` each carried their own
range list, so CGNAT and metadata ranges were blocked on one path and allowed on the other,
and both validated a URL and then let httpx resolve the hostname a second time - a window a
rebinding record walks straight through.
"""

import httpx
import pytest

from core.netguard import BlockedAddressError, is_public_ip, validate
from modules.tools.web import WebOptions, WebToolError, fetch_web_page


def _resolver(addresses: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("core.netguard._resolve", lambda host, port: list(addresses))


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://127.0.0.1/admin", "private"),
        ("http://0.0.0.0/", "private"),
        ("http://10.1.2.3/", "private"),
        ("http://192.168.1.1/", "private"),
        ("http://100.64.0.1/", "private"),  # CGNAT: blocked by one old policy only
        ("http://169.254.169.254/latest/meta-data/", "private"),
        ("http://[::1]/", "private"),
        ("http://[::ffff:127.0.0.1]/", "private"),
        ("https://metadata.google.internal/", "internal"),
        ("http://localhost/", "loopback"),
        ("http://localhost:8080/", "ports"),
        ("https://user:pw@93.184.216.34/", "credentials"),
        ("https://93.184.216.34:8443/", "ports"),
        ("ftp://93.184.216.34/", "scheme"),
    ],
)
def test_the_policy_blocks_every_local_and_credentialed_shape(url: str, reason: str) -> None:
    with pytest.raises(BlockedAddressError, match=f"(?i){reason}"):
        validate(url)


def test_a_public_host_is_pinned_to_its_vetted_address(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolver(["93.184.216.34"], monkeypatch)
    target = validate("https://docs.example.com/runbook?page=2")

    assert target.connect_ip == "93.184.216.34"
    assert target.connect_url() == "https://93.184.216.34/runbook?page=2"
    assert target.host_header() == "docs.example.com"


def test_one_internal_answer_poisons_the_whole_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """A round-robin record must not smuggle one internal address past the check."""
    _resolver(["93.184.216.34", "10.0.0.7"], monkeypatch)
    with pytest.raises(BlockedAddressError, match="private or reserved"):
        validate("https://docs.example.com/")


def test_a_non_default_port_keeps_its_authority(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolver(["93.184.216.34"], monkeypatch)
    target = validate("https://docs.example.com:8443/x", ports=(8443,))
    assert target.connect_url() == "https://93.184.216.34:8443/x"
    assert target.host_header() == "docs.example.com:8443"


def test_is_public_ip_matches_the_single_definition() -> None:
    assert is_public_ip("93.184.216.34") is True
    for blocked in ("127.0.0.1", "10.0.0.1", "100.64.0.1", "169.254.169.254", "::1", "nonsense"):
        assert is_public_ip(blocked) is False


async def test_fetch_connects_to_the_pinned_ip_not_the_hostname(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolver(["93.184.216.34"], monkeypatch)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, headers={"content-type": "text/plain; charset=utf-8"}, text="runbook body"
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        payload = await fetch_web_page(
            "https://docs.example.com/runbook", options=WebOptions(), client=client
        )

    assert len(seen) == 1
    assert seen[0].url.host == "93.184.216.34"
    assert seen[0].headers["host"] == "docs.example.com"
    assert seen[0].extensions["sni_hostname"] == "docs.example.com"
    # The reader still sees the URL it asked for, never the pinned address.
    assert payload["url"] == "https://docs.example.com/runbook"


async def test_a_redirect_to_an_internal_host_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def resolve(host: str, port: int) -> list[str]:
        return ["10.0.0.7"] if host == "internal.corp" else ["93.184.216.34"]

    monkeypatch.setattr("core.netguard._resolve", resolve)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://internal.corp/secret"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(WebToolError, match="private or reserved"):
            await fetch_web_page("https://docs.example.com/", options=WebOptions(), client=client)

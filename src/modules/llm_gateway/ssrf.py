"""Endpoint policy for operator-supplied LLM base URLs.

The rules live in `core.netguard`, which the web-fetch tools share: one address policy
means a range cannot be blocked on one path and allowed on the other, and this wrapper
only adds the LLM-specific framing (HTTPS unless local mode, and any port so a
self-hosted server on :8000 or :11434 still works).
"""

from core.netguard import BlockedAddressError, UnresolvableHostError, validate


class SSRFBlockedError(ValueError):
    """Raised when a custom endpoint URL violates anti-SSRF policy."""


def validate_custom_base_url(url: str, *, allow_local: bool = False) -> str:
    """Validate scheme, host, credentials and resolved addresses of a custom endpoint."""
    cleaned = url.strip().rstrip("/")
    try:
        validate(
            cleaned,
            schemes=("http", "https") if allow_local else ("https",),
            ports=None,
            allow_loopback=allow_local,
        )
    except UnresolvableHostError:
        # A host that does not resolve is not a policy violation: the caller reports it as
        # unreachable instead of claiming the address was refused.
        raise
    except BlockedAddressError as exc:
        raise SSRFBlockedError(str(exc)) from exc
    return cleaned

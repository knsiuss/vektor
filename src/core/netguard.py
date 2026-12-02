"""One outbound-address policy for every request the app makes.

Web fetches and operator-supplied LLM endpoints used to carry two different policies: one
blocked only non-global addresses (so CGNAT and metadata ranges diverged between paths),
the other had no port allowlist and accepted `https://user:pass@host`. Both also validated
the URL and then let httpx resolve the hostname again, which is a TOCTOU window a
rebinding record can walk through.

This module owns the decisions and hands back a *pinned* target: the caller connects to
`connect_ip` while presenting the real hostname for TLS and the Host header.
"""

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

BLOCKED_HOSTNAMES = frozenset(
    {
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "instance-data.ec2.internal",
    }
)
BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".localdomain")


class BlockedAddressError(ValueError):
    """Raised when a URL or the address it resolves to violates the egress policy."""


class UnresolvableHostError(BlockedAddressError):
    """Raised when the host does not resolve.

    Kept distinct from a policy rejection so a caller can decide: a fetch reports it as an
    unreachable target, while an endpoint written by an operator is refused outright.
    """


@dataclass(frozen=True, slots=True)
class PinnedTarget:
    """A validated URL plus the single address the socket must actually reach."""

    url: str
    scheme: str
    host: str
    port: int
    connect_ip: str

    @property
    def is_ip_literal(self) -> bool:
        return self.host == self.connect_ip

    def connect_url(self) -> str:
        """URL whose authority is the pinned IP, so no second resolution can happen."""
        parsed = urlparse(self.url)
        literal = f"[{self.connect_ip}]" if ":" in self.connect_ip else self.connect_ip
        default = 443 if self.scheme == "https" else 80
        authority = literal if self.port == default else f"{literal}:{self.port}"
        return parsed._replace(netloc=authority).geturl()

    def host_header(self) -> str:
        """Host header and SNI name: the name the caller asked for, never the IP."""
        default = 443 if self.scheme == "https" else 80
        return self.host if self.port == default else f"{self.host}:{self.port}"


_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")


def is_public_ip(address: str) -> bool:
    """True only for a globally routable unicast address.

    Explicitly rejects multicast, NAT64-wrapped addresses, and IPv4-mapped IPv6
    addresses in addition to loopback, RFC1918, link-local, CGNAT, and reserved ranges.
    """
    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return is_public_ip(str(parsed.ipv4_mapped))
        if parsed in _NAT64_WELL_KNOWN or parsed in _NAT64_LOCAL:
            return False
    return (
        parsed.is_global
        and not parsed.is_multicast
        and not parsed.is_private
        and not parsed.is_loopback
        and not parsed.is_link_local
        and not parsed.is_reserved
        and not parsed.is_unspecified
    )


def _is_allowed_ip(address: str, *, allow_loopback: bool) -> bool:
    parsed = ipaddress.ip_address(address.split("%", 1)[0])
    if allow_loopback and parsed.is_loopback:
        return True
    return is_public_ip(address)


def _resolve(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnresolvableHostError(f"Could not resolve host '{host}'.") from exc
    return sorted({str(info[4][0]) for info in infos})


def validate(
    url: str,
    *,
    schemes: tuple[str, ...] = ("http", "https"),
    ports: tuple[int, ...] | None = (80, 443),
    allow_loopback: bool = False,
) -> PinnedTarget:
    """Validate a URL and pin it to one vetted address.

    `ports=None` means "any port", which self-hosted model servers need; every other
    caller leaves the default allowlist in place.
    """
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in schemes:
        raise BlockedAddressError(f"Unsupported URL scheme: {scheme or 'none'}.")
    if parsed.username or parsed.password:
        raise BlockedAddressError("URLs with embedded credentials are not allowed.")

    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise BlockedAddressError("URL is missing a host.")

    default_port = 443 if scheme == "https" else 80
    port = parsed.port or default_port
    if ports is not None and port not in ports:
        allowed = ", ".join(str(item) for item in ports)
        raise BlockedAddressError(f"Only ports {allowed} can be reached.")

    if host in BLOCKED_HOSTNAMES or host.endswith(BLOCKED_HOST_SUFFIXES):
        raise BlockedAddressError("Internal hosts cannot be reached.")
    if host == "localhost" and not allow_loopback:
        raise BlockedAddressError("Loopback hosts cannot be reached.")

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        if not _is_allowed_ip(str(literal), allow_loopback=allow_loopback):
            raise BlockedAddressError("Private or reserved addresses cannot be reached.")
        return PinnedTarget(
            url=cleaned, scheme=scheme, host=host, port=port, connect_ip=str(literal)
        )

    addresses = _resolve(host, port)
    if not addresses:
        raise BlockedAddressError(f"Could not resolve host '{host}'.")
    for address in addresses:
        # Pin only after every answer is vetted: a round-robin record must not be able to
        # smuggle one internal address past the check.
        if not _is_allowed_ip(address, allow_loopback=allow_loopback):
            raise BlockedAddressError(
                f"Host '{host}' resolves to a private or reserved address."
            )
    return PinnedTarget(url=cleaned, scheme=scheme, host=host, port=port, connect_ip=addresses[0])

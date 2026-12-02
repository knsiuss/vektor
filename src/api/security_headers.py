"""Response hardening headers that every API response must carry.

The API only serves JSON and server-sent events, so the policy can be absolute:
nothing is loaded, nothing is framed, and no body may be sniffed into another type.
Widget traffic is the one exception, because a customer's page reads it cross-origin.
"""

from collections.abc import Awaitable, Callable

from fastapi import Request, Response

_API_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
PUBLIC_PREFIX = "/api/v1/public/"


def _is_public_widget_path(path: str) -> bool:
    return path.startswith(PUBLIC_PREFIX)


async def security_headers_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Attach the browser-facing hardening headers to the response, preserving handlers' own."""
    response = await call_next(request)
    headers = response.headers

    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("Referrer-Policy", "no-referrer")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("Content-Security-Policy", _API_CONTENT_SECURITY_POLICY)
    headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()"
    )
    # A widget response has to stay readable from the customer's own origin; every other
    # response belongs to this deployment only.
    headers.setdefault(
        "Cross-Origin-Resource-Policy",
        "cross-origin" if _is_public_widget_path(request.url.path) else "same-site",
    )
    # Conversations, uploads and usage records must not be retained by any intermediary.
    headers.setdefault("Cache-Control", "no-store")

    if request.url.scheme == "https":
        headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    return response

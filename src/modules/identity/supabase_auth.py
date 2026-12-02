"""Verify Supabase Auth JWTs (ES256 via JWKS or HS256 via shared secret) and map to Principals."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

import jwt
from fastapi import Request
from jwt import PyJWKClient

from modules.identity.principal import ROLE_MEMBER, Principal

logger = logging.getLogger(__name__)


def extract_bearer_jwt(request: Request) -> str | None:
    """Return the raw JWT from Authorization: Bearer <token>, if it looks like a JWT."""
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return None
    token = auth[7:].strip()
    return token if token.count(".") == 2 else None


@lru_cache(maxsize=4)
def _jwks_client(jwks_url: str) -> PyJWKClient:
    return PyJWKClient(jwks_url, cache_keys=True)


def verify_supabase_jwt(
    token: str,
    *,
    secret: str | None = None,
    supabase_url: str | None = None,
) -> Principal | None:
    """Verify a Supabase JWT and return a Principal, or None when it is not acceptable.

    Both inputs come from `Settings`, so "is Supabase configured" has exactly one answer:
    a deployment that verifies tokens can never simultaneously allow open access.
    """
    url = (supabase_url or "").strip().rstrip("/")
    payload: dict[str, Any] | None = None

    if url:
        jwks_url = f"{url}/auth/v1/.well-known/jwks.json"
        try:
            signing_key = _jwks_client(jwks_url).get_signing_key_from_jwt(token)
            payload = jwt.decode(
                token,
                signing_key.key,
                algorithms=["ES256", "RS256"],
                audience="authenticated",
                issuer=f"{url}/auth/v1",
                leeway=60,
                options={"require": ["exp", "sub"]},
            )
        except jwt.PyJWTError as exc:
            # No asymmetric key matched. Do not silently switch to the shared secret:
            # a token crafted with a bogus `kid` would otherwise be judged under HS256.
            logger.warning("supabase_jwks_decode_failed: %s", type(exc).__name__)
            return None
    elif secret:
        try:
            payload = jwt.decode(
                token,
                secret,
                algorithms=["HS256"],
                audience="authenticated",
                leeway=60,
                options={"require": ["exp", "sub"]},
            )
        except jwt.PyJWTError:
            return None
    else:
        return None

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        return None

    return Principal(
        user_id=sub,
        tenant_id=f"user:{sub}",
        roles=frozenset({ROLE_MEMBER}),
    )

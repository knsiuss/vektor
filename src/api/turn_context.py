"""Batched per-turn context loader with short-TTL cache and explicit write invalidation."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from modules.identity.principal import Principal
from modules.llm_gateway.models import TenantPolicy
from modules.prompts.repository import PromptRepository
from modules.settings.repository import ProviderSettingRepository


@dataclass(frozen=True, slots=True)
class TurnContext:
    """Pre-turn user & tenant state fetched once instead of 4-5 serial queries."""

    selected_model: str | None
    system_prompt: str | None
    allowed_models: tuple[str, ...]
    fallback_models: tuple[str, ...]
    pii_redaction_enabled: bool


_CACHE_TTL_SECONDS = 5.0
_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple[int, str, str], tuple[float, TurnContext]] = {}


def _bind_id(session: AsyncSession) -> int:
    try:
        bind = session.get_bind()
        return id(bind)
    except Exception:
        return 0


def _parse_model_list(raw_json: str | None) -> tuple[str, ...]:
    if not raw_json:
        return ()
    try:
        parsed = json.loads(raw_json)
    except ValueError:
        return ()
    if not isinstance(parsed, list):
        return ()
    return tuple(str(item).strip() for item in parsed if str(item).strip())


async def load_turn_context(
    session: AsyncSession,
    principal: Principal,
) -> TurnContext:
    """Fetch user model, custom prompt, and tenant policy with a 5s per-engine cache."""
    bind_key = _bind_id(session)
    cache_key = (bind_key, principal.tenant_id, principal.user_id)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(cache_key)
        if cached is not None and cached[0] > now:
            return cached[1]

    setting = await ProviderSettingRepository(session=session).get(
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
    )
    selected_model = setting.model if setting and setting.model else None
    system_prompt = await PromptRepository(
        session, tenant_id=principal.tenant_id, user_id=principal.user_id
    ).get("system")

    policy = (
        await session.execute(
            select(TenantPolicy).where(TenantPolicy.tenant_id == principal.tenant_id)
        )
    ).scalar_one_or_none()
    allowed = _parse_model_list(policy.allowed_models_json) if policy else ()
    fallbacks = _parse_model_list(getattr(policy, "fallback_models_json", "[]")) if policy else ()
    pii_enabled = bool(getattr(policy, "pii_redaction_enabled", False)) if policy else False

    ctx = TurnContext(
        selected_model=selected_model,
        system_prompt=system_prompt,
        allowed_models=allowed,
        fallback_models=fallbacks,
        pii_redaction_enabled=pii_enabled,
    )
    with _CACHE_LOCK:
        if len(_CACHE) > 2048:
            _CACHE.clear()
        _CACHE[cache_key] = (now + _CACHE_TTL_SECONDS, ctx)
    return ctx


def invalidate_turn_context(*, tenant_id: str, user_id: str | None = None) -> None:
    """Evict cached TurnContext entries when settings, prompts, or tenant policies change."""
    with _CACHE_LOCK:
        keys = [
            k
            for k in _CACHE
            if k[1] == tenant_id and (user_id is None or k[2] == user_id)
        ]
        for key in keys:
            _CACHE.pop(key, None)

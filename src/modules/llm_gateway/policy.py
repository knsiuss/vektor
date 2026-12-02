"""Tenant model allowlist, enforced where the model is actually chosen.

`KeyResolver.resolve` already refused a disallowed model, but the chat path never called
it: `ChatTurnInput.model` went straight to the provider, so any member could select any
model - billed to the deployment key - while the policy looked enforced.
"""

import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from modules.llm_gateway.models import TenantPolicy


async def allowed_models(session: AsyncSession, tenant_id: str) -> list[str]:
    """Models this tenant may select. Empty means no restriction is configured."""
    stmt = select(TenantPolicy).where(TenantPolicy.tenant_id == tenant_id)
    policy = (await session.execute(stmt)).scalar_one_or_none()
    if policy is None:
        return []
    try:
        parsed = json.loads(policy.allowed_models_json or "[]")
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item).strip() for item in parsed if str(item).strip()]


def is_model_allowed(requested: str | None, allowed: list[str]) -> bool:
    """A request with no explicit model, or a tenant with no allowlist, always passes."""
    if not requested or not allowed:
        return True
    return requested in allowed

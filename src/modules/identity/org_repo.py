"""Repository for organization workspaces and RBAC memberships."""

from __future__ import annotations

import re

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from modules.identity.org_models import ORG_ROLES, Organization, OrgMembership

_SLUG_RE = re.compile(r"[^a-z0-9-]+")


class OrgError(Exception):
    """Base error for organization operations."""


class OrgPermissionError(OrgError):
    """Raised when caller lacks owner/admin privilege in the organization."""


class OrgNotFoundError(OrgError):
    """Raised when the organization or membership does not exist."""


class OrgRepository:
    """Tenant-safe persistence for multi-user organizations and role memberships."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_org(self, *, name: str, slug: str, owner_user_id: str) -> Organization:
        clean_slug = _SLUG_RE.sub("-", slug.strip().lower()).strip("-")[:64]
        if not clean_slug:
            raise OrgError("Organization slug must contain alphanumeric characters.")
        existing = (
            await self._session.execute(select(Organization).where(Organization.slug == clean_slug))
        ).scalar_one_or_none()
        if existing is not None:
            raise OrgError(f"Organization slug '{clean_slug}' is already taken.")

        org = Organization(name=name.strip()[:128], slug=clean_slug)
        self._session.add(org)
        await self._session.flush()
        self._session.add(OrgMembership(org_id=org.id, user_id=owner_user_id, role="owner"))
        await self._session.flush()
        return org

    async def list_for_user(self, user_id: str) -> list[tuple[Organization, str]]:
        stmt = (
            select(Organization, OrgMembership.role)
            .join(OrgMembership, OrgMembership.org_id == Organization.id)
            .where(OrgMembership.user_id == user_id)
            .order_by(Organization.created_at.desc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [(org, str(role)) for org, role in rows]

    async def get_membership(self, org_id: str, user_id: str) -> OrgMembership | None:
        stmt = select(OrgMembership).where(
            OrgMembership.org_id == org_id,
            OrgMembership.user_id == user_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def _require_manager(self, org_id: str, actor_user_id: str) -> OrgMembership:
        actor = await self.get_membership(org_id, actor_user_id)
        if actor is None:
            raise OrgNotFoundError("Organization not found.")
        if actor.role not in ("owner", "admin"):
            raise OrgPermissionError("Organization owner or admin role required.")
        return actor

    async def upsert_member(
        self,
        *,
        org_id: str,
        actor_user_id: str,
        target_user_id: str,
        role: str,
    ) -> OrgMembership:
        actor = await self._require_manager(org_id, actor_user_id)
        if role not in ORG_ROLES:
            raise OrgError(f"Invalid role '{role}'.")
        if role == "owner" and actor.role != "owner":
            raise OrgPermissionError("Only an organization owner can assign the owner role.")

        existing = await self.get_membership(org_id, target_user_id)
        if existing is not None:
            if existing.role == "owner" and role != "owner":
                await self._ensure_another_owner(org_id, excluding=target_user_id)
            existing.role = role
            await self._session.flush()
            return existing

        member = OrgMembership(org_id=org_id, user_id=target_user_id, role=role)
        self._session.add(member)
        await self._session.flush()
        return member

    async def remove_member(self, *, org_id: str, actor_user_id: str, target_user_id: str) -> None:
        actor = await self._require_manager(org_id, actor_user_id)
        target = await self.get_membership(org_id, target_user_id)
        if target is None:
            raise OrgNotFoundError("Member not found.")
        if target.role == "owner":
            if actor.role != "owner":
                raise OrgPermissionError("Only an owner can remove another owner.")
            await self._ensure_another_owner(org_id, excluding=target_user_id)
        await self._session.delete(target)
        await self._session.flush()

    async def _ensure_another_owner(self, org_id: str, *, excluding: str) -> None:
        stmt = select(func.count(OrgMembership.id)).where(
            OrgMembership.org_id == org_id,
            OrgMembership.role == "owner",
            OrgMembership.user_id != excluding,
        )
        others = int((await self._session.execute(stmt)).scalar_one())
        if others == 0:
            raise OrgError("Organization must retain at least one owner.")

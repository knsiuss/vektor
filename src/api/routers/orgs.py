"""Organization workspace and granular RBAC membership endpoints."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db_session, get_principal
from modules.identity.org_repo import OrgError, OrgNotFoundError, OrgPermissionError, OrgRepository
from modules.identity.principal import Principal

router = APIRouter(prefix="/api/v1/orgs", tags=["organizations"])


class OrgCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    slug: str = Field(min_length=1, max_length=64)


class OrgOut(BaseModel):
    id: str
    slug: str
    name: str
    role: str
    created_at: datetime


class OrgMemberIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=128)
    role: Literal["owner", "admin", "operator", "member", "viewer"] = "member"


class OrgMemberOut(BaseModel):
    id: str
    org_id: str
    user_id: str
    role: str
    created_at: datetime


@router.get("", response_model=list[OrgOut])
async def list_orgs(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> list[OrgOut]:
    rows = await OrgRepository(session).list_for_user(principal.user_id)
    return [
        OrgOut(id=org.id, slug=org.slug, name=org.name, role=role, created_at=org.created_at)
        for org, role in rows
    ]


@router.post("", response_model=OrgOut, status_code=status.HTTP_201_CREATED)
async def create_org(
    payload: OrgCreateIn,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> OrgOut:
    try:
        org = await OrgRepository(session).create_org(
            name=payload.name,
            slug=payload.slug,
            owner_user_id=principal.user_id,
        )
    except OrgError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return OrgOut(id=org.id, slug=org.slug, name=org.name, role="owner", created_at=org.created_at)


@router.post("/{org_id}/members", response_model=OrgMemberOut, status_code=status.HTTP_201_CREATED)
async def add_org_member(
    org_id: str,
    payload: OrgMemberIn,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> OrgMemberOut:
    try:
        member = await OrgRepository(session).upsert_member(
            org_id=org_id,
            actor_user_id=principal.user_id,
            target_user_id=payload.user_id,
            role=payload.role,
        )
    except OrgNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except OrgPermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except OrgError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return OrgMemberOut(
        id=member.id,
        org_id=member.org_id,
        user_id=member.user_id,
        role=member.role,
        created_at=member.created_at,
    )


@router.delete("/{org_id}/members/{target_user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_org_member(
    org_id: str,
    target_user_id: str,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    principal: Annotated[Principal, Depends(get_principal)],
) -> None:
    try:
        await OrgRepository(session).remove_member(
            org_id=org_id,
            actor_user_id=principal.user_id,
            target_user_id=target_user_id,
        )
    except OrgNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except OrgPermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except OrgError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

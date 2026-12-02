"""Tenant-scoped persistence and AES-GCM secret sealing for external MCP servers."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models import new_uuid
from modules.llm_gateway.vault import decrypt_value, encrypt_value
from modules.mcp_client.models import ExternalMCPServer


class ExternalMCPRepository:
    """CRUD repository for external MCP servers bound strictly to tenant_id."""

    def __init__(self, session: AsyncSession, *, master_key: str | None = None) -> None:
        self._session = session
        self._master_key = master_key

    async def list_servers(self, tenant_id: str) -> list[ExternalMCPServer]:
        stmt = (
            select(ExternalMCPServer)
            .where(ExternalMCPServer.tenant_id == tenant_id)
            .order_by(ExternalMCPServer.created_at.desc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_server(self, tenant_id: str, server_id: str) -> ExternalMCPServer | None:
        stmt = select(ExternalMCPServer).where(
            ExternalMCPServer.id == server_id,
            ExternalMCPServer.tenant_id == tenant_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_server(
        self,
        *,
        tenant_id: str,
        name: str,
        base_url: str,
        auth_header: str | None = None,
        enabled: bool = True,
    ) -> ExternalMCPServer:
        server_id = new_uuid()
        sealed: str | None = None
        if auth_header and auth_header.strip():
            if not self._master_key:
                raise ValueError("KMS master key is required to encrypt MCP credentials.")
            sealed = encrypt_value(
                auth_header.strip(),
                master_key=self._master_key,
                tenant_id=tenant_id,
                key_id=server_id,
            )
        row = ExternalMCPServer(
            id=server_id,
            tenant_id=tenant_id,
            name=name.strip()[:128],
            base_url=base_url.strip()[:512],
            auth_header_ciphertext=sealed,
            enabled=enabled,
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def delete_server(self, tenant_id: str, server_id: str) -> bool:
        row = await self.get_server(tenant_id, server_id)
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.flush()
        return True

    def decrypt_auth_header(self, server: ExternalMCPServer) -> str | None:
        if not server.auth_header_ciphertext:
            return None
        if not self._master_key:
            raise ValueError("KMS master key is required to decrypt MCP credentials.")
        return decrypt_value(
            server.auth_header_ciphertext,
            master_key=self._master_key,
            tenant_id=server.tenant_id,
            key_id=server.id,
        )

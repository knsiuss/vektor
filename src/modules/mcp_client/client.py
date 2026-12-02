"""SSRF-hardened JSON-RPC 2.0 client for external Streamable HTTP MCP servers."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from core.netguard import BlockedAddressError, validate


class MCPClientError(Exception):
    """Raised when an external MCP request fails validation or transport."""


class MCPSSRFError(MCPClientError):
    """Raised when an external MCP URL or redirect violates SSRF policy."""


class ExternalMCPClient:
    """Thin async MCP client using netguard IP pinning and disabled redirects."""

    def __init__(
        self,
        *,
        allow_local: bool = False,
        timeout_seconds: float = 15.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._allow_local = allow_local
        self._timeout = timeout_seconds
        self._client = client

    async def list_tools(
        self,
        base_url: str,
        *,
        auth_header: str | None = None,
    ) -> list[dict[str, Any]]:
        result = await self._rpc(base_url, "tools/list", {}, auth_header=auth_header)
        tools = result.get("tools") if isinstance(result, dict) else None
        return list(tools) if isinstance(tools, list) else []

    async def call_tool(
        self,
        base_url: str,
        *,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        auth_header: str | None = None,
    ) -> Any:
        return await self._rpc(
            base_url,
            "tools/call",
            {"name": tool_name, "arguments": arguments or {}},
            auth_header=auth_header,
        )

    async def _rpc(
        self,
        base_url: str,
        method: str,
        params: dict[str, Any],
        *,
        auth_header: str | None = None,
    ) -> Any:
        try:
            target = await asyncio.to_thread(
                validate,
                base_url.strip(),
                schemes=("https", "http") if self._allow_local else ("https",),
                ports=None,
                allow_loopback=self._allow_local,
            )
        except BlockedAddressError as exc:
            raise MCPSSRFError(f"Blocked external MCP URL: {exc}") from exc

        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Host": target.host_header(),
        }
        if auth_header:
            headers["Authorization"] = auth_header

        own_client = self._client is None
        active = self._client or httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=False,
        )
        try:
            req = active.build_request(
                "POST",
                target.connect_url(),
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                headers=headers,
            )
            if target.scheme == "https" and not target.is_ip_literal:
                req.extensions["sni_hostname"] = target.host
            resp = await active.send(req, follow_redirects=False)
            if resp.status_code in (301, 302, 303, 307, 308):
                raise MCPSSRFError("External MCP server attempted a redirect.")
            if resp.status_code >= 400:
                raise MCPClientError(f"External MCP server returned HTTP {resp.status_code}.")
            payload = resp.json()
        except MCPClientError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise MCPClientError(f"External MCP transport failed: {exc}") from exc
        finally:
            if own_client:
                await active.aclose()

        if isinstance(payload, dict) and payload.get("error"):
            err = payload["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise MCPClientError(f"External MCP JSON-RPC error: {msg}")
        return payload.get("result") if isinstance(payload, dict) else payload

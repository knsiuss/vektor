from typing import Any

from approval_harness import SingleMutationProvider, approval_client

_ALLOWED_ONLY = {
    "key_mode": "byok",
    "allowed_models": ["allowed-model"],
    "daily_cap_usd": None,
    "fallback_to_credits": False,
}


async def test_a_model_outside_the_tenant_allowlist_is_refused_before_generation() -> None:
    """Verify the allowlist is enforced where the model is chosen, not just stored."""
    executed: list[dict[str, Any]] = []
    provider = SingleMutationProvider(tool_name="get_system_health", arguments="{}")
    async with approval_client(provider, executed) as client:
        policy = await client.put(
            "/api/v1/tenant/policy",
            json=_ALLOWED_ONLY,
        )
        assert policy.status_code == 200

        refused = await client.post(
            "/api/v1/chat",
            json={"message": "Hi", "model": "forbidden-model", "retrieval_mode": "off"},
        )
        assert refused.status_code == 403
        assert "tenant policy" in refused.json()["detail"]
        assert provider.calls == 0

        allowed = await client.post(
            "/api/v1/chat",
            json={"message": "Hi", "model": "allowed-model", "retrieval_mode": "off"},
        )
        assert allowed.status_code == 200


async def test_a_streaming_turn_cannot_bypass_the_allowlist() -> None:
    """Verify the SSE path enforces the same policy as the JSON path."""
    executed: list[dict[str, Any]] = []
    provider = SingleMutationProvider(tool_name="get_system_health", arguments="{}")
    async with approval_client(provider, executed) as client:
        assert (await client.put("/api/v1/tenant/policy", json=_ALLOWED_ONLY)).status_code == 200
        refused = await client.post(
            "/api/v1/chat/stream",
            json={"message": "Hi", "model": "forbidden-model", "retrieval_mode": "off"},
        )

    assert refused.status_code == 403

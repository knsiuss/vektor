from typing import Any

from approval_harness import SingleMutationProvider, approval_client


async def test_a_refused_mutation_becomes_an_executable_approval() -> None:
    """Verify the block is not a dead end: it queues a draft an operator can then run."""
    executed: list[dict[str, Any]] = []
    provider = SingleMutationProvider(
        tool_name="restart_worker",
        arguments='{"name": "billing-1"}',
    )
    async with approval_client(provider, executed) as client:
        turn = await client.post(
            "/api/v1/chat",
            json={"message": "Restart billing worker", "retrieval_mode": "off"},
        )
        assert turn.json()["tool_calls"][0]["status"] == "blocked"
        assert executed == []

        pending = await client.get("/api/v1/approvals", params={"status": "pending"})
        drafts = pending.json()
        assert len(drafts) == 1
        assert drafts[0]["tool_name"] == "restart_worker"
        assert drafts[0]["arguments"] == {"name": "billing-1"}

        approval_id = drafts[0]["id"]
        decided = await client.post(
            f"/api/v1/approvals/{approval_id}/decision",
            json={"decision": "approved"},
        )
        assert decided.status_code == 200

        executed_res = await client.post(f"/api/v1/approvals/{approval_id}/execute")
        assert executed_res.status_code == 200
        assert executed_res.json()["status"] == "executed"

    assert executed == [{"name": "billing-1"}]


async def test_the_same_refused_call_is_queued_once_per_conversation() -> None:
    """Verify a retried identical tool call does not flood the operator queue."""
    executed: list[dict[str, Any]] = []
    provider = SingleMutationProvider(
        tool_name="restart_worker",
        arguments='{"name": "billing-1"}',
    )
    async with approval_client(provider, executed) as client:
        first = await client.post(
            "/api/v1/chat",
            json={"message": "Restart billing worker", "retrieval_mode": "off"},
        )
        conversation_id = first.json()["conversation_id"]

        provider.calls = 0
        await client.post(
            "/api/v1/chat",
            json={
                "message": "Restart billing worker again",
                "retrieval_mode": "off",
                "conversation_id": conversation_id,
            },
        )
        drafts = (await client.get("/api/v1/approvals")).json()

    assert len(drafts) == 1

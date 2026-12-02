"""Sandbox isolation: one workspace per tenant, and no unattributable command.

Every tenant used to share one host directory (and one SSH target), so a command run for
one tenant could read the files another left behind. These tests pin the per-tenant
workspace, the traversal refusal and the container hardening flags.
"""

from pathlib import Path

import pytest

from core.config.settings import Settings
from modules.sandbox.backend import (
    DisabledSandbox,
    DockerSandbox,
    SandboxIsolationError,
    SandboxResult,
    SSHSandbox,
    build_sandbox_backend,
)


async def test_sandbox_backend_selection_and_disabled_safety() -> None:
    disabled_cfg = Settings(_env_file=None, sandbox_backend="disabled")  # type: ignore[call-arg]
    disabled = build_sandbox_backend(disabled_cfg)
    assert isinstance(disabled, DisabledSandbox)
    res = await disabled.run("echo hi", tenant_id="acme")
    assert res.exit_code == 126
    assert "disabled" in res.stderr.lower()

    docker_cfg = Settings(_env_file=None, sandbox_backend="docker")  # type: ignore[call-arg]
    assert isinstance(build_sandbox_backend(docker_cfg), DockerSandbox)

    ssh_cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        sandbox_backend="ssh",
        sandbox_ssh_target="ops@10.0.0.5",
    )
    assert isinstance(build_sandbox_backend(ssh_cfg), SSHSandbox)

    empty_ssh = SSHSandbox(target="")
    empty_res = await empty_ssh.run("uptime", tenant_id="acme")
    assert empty_res.exit_code == 1


def test_each_tenant_gets_its_own_workspace(tmp_path: Path) -> None:
    sandbox = DockerSandbox(workspace_dir=str(tmp_path))
    acme = sandbox.workspace_for("acme")
    globex = sandbox.workspace_for("globex")
    assert acme != globex
    assert acme.parent == tmp_path.resolve()
    assert globex.parent == tmp_path.resolve()


@pytest.mark.parametrize("bad", ["", "  ", "../escape", "acme/../globex", "a/b", "a b"])
def test_an_unattributable_or_escaping_tenant_is_refused(tmp_path: Path, bad: str) -> None:
    sandbox = DockerSandbox(workspace_dir=str(tmp_path))
    with pytest.raises(SandboxIsolationError):
        sandbox.workspace_for(bad)


async def test_docker_run_mounts_only_the_tenant_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[list[str]] = []

    async def fake_exec(cmd: list[str], *, timeout_seconds: float) -> SandboxResult:
        captured.append(cmd)
        return SandboxResult(exit_code=0, stdout="ok", stderr="")

    monkeypatch.setattr("modules.sandbox.backend._exec_subprocess", fake_exec)
    sandbox = DockerSandbox(workspace_dir=str(tmp_path))
    await sandbox.run("uptime", tenant_id="acme")

    cmd = captured[0]
    mount = cmd[cmd.index("-v") + 1]
    assert mount == f"{(tmp_path / 'acme').resolve()}:/workspace:rw"
    for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--pids-limit", "--memory"):
        assert flag in cmd or any(flag.startswith(item) for item in cmd)


async def test_ssh_run_is_scoped_to_the_tenant_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[list[str]] = []

    async def fake_exec(cmd: list[str], *, timeout_seconds: float) -> SandboxResult:
        captured.append(cmd)
        return SandboxResult(exit_code=0, stdout="", stderr="")

    monkeypatch.setattr("modules.sandbox.backend._exec_subprocess", fake_exec)
    await SSHSandbox(target="ops@10.0.0.5").run("uptime", tenant_id="acme")

    script = captured[0][-1]
    assert "/srv/vektor/acme" in script
    assert script.endswith("&& uptime")


async def test_ssh_refuses_a_tenant_that_would_escape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exec(cmd: list[str], *, timeout_seconds: float) -> SandboxResult:
        raise AssertionError("no command should be dispatched")

    monkeypatch.setattr("modules.sandbox.backend._exec_subprocess", fake_exec)
    with pytest.raises(SandboxIsolationError):
        await SSHSandbox(target="ops@10.0.0.5").run("uptime", tenant_id="../root")

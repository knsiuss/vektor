import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

_MAX_OUTPUT_CHARS = 8000
_TENANT_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SSH_ROOT = "/srv/vektor"


class SandboxIsolationError(Exception):
    """Raised when a command cannot be attributed to exactly one tenant workspace."""


def _tenant_slug(tenant_id: str) -> str:
    """Return a filesystem-safe workspace name, or refuse to guess one.

    A shared workspace let one tenant read another's files, so an unattributable command
    is an error rather than a fallback.
    """
    slug = (tenant_id or "").strip()
    if not slug or not _TENANT_SLUG.match(slug) or ".." in slug:
        raise SandboxIsolationError(
            "Sandbox commands require a tenant identifier (alphanumeric, dot, dash)."
        )
    return slug


@dataclass(frozen=True, slots=True)
class SandboxResult:
    """Captured result from a sandboxed command execution."""

    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False


@runtime_checkable
class SandboxBackend(Protocol):
    """Contract for isolated command execution without host .env exposure."""

    async def run(
        self,
        command: str,
        *,
        timeout_seconds: float = 15.0,
        tenant_id: str,
    ) -> SandboxResult:
        """Execute a shell command inside this tenant's isolated workspace."""
        ...


class DisabledSandbox:
    """Safe default backend that refuses terminal execution."""

    async def run(
        self,
        command: str,
        *,
        timeout_seconds: float = 15.0,
        tenant_id: str,
    ) -> SandboxResult:
        _ = (command, timeout_seconds, tenant_id)
        return SandboxResult(
            exit_code=126,
            stdout="",
            stderr="Sandbox execution is disabled (VEKTOR_SANDBOX_BACKEND=disabled).",
        )


class DockerSandbox:
    """Runs commands inside an isolated Docker container without host .env access."""

    def __init__(
        self,
        *,
        image: str = "python:3.12-slim",
        workspace_dir: str = "./sandbox_workspace",
    ) -> None:
        self._image = image
        self._root = Path(workspace_dir).resolve()

    def workspace_for(self, tenant_id: str) -> Path:
        """Per-tenant directory, verified to stay inside the configured root."""
        workspace = (self._root / _tenant_slug(tenant_id)).resolve()
        if workspace != self._root and self._root not in workspace.parents:
            raise SandboxIsolationError("Resolved workspace escaped the sandbox root.")
        return workspace

    async def run(
        self,
        command: str,
        *,
        timeout_seconds: float = 15.0,
        tenant_id: str,
    ) -> SandboxResult:
        workspace = self.workspace_for(tenant_id)
        workspace.mkdir(parents=True, exist_ok=True)
        cmd = [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--read-only",
            "--user",
            "65534:65534",
            "--cap-drop=ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "128",
            "--memory",
            "512m",
            "--cpus",
            "1",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid",
            "-v",
            f"{workspace}:/workspace:rw",
            "-w",
            "/workspace",
            self._image,
            "sh",
            "-c",
            command,
        ]
        return await _exec_subprocess(cmd, timeout_seconds=timeout_seconds)


class SSHSandbox:
    """Runs commands on an authorized remote host over SSH."""

    def __init__(self, *, target: str) -> None:
        self._target = target.strip()

    async def run(
        self,
        command: str,
        *,
        timeout_seconds: float = 15.0,
        tenant_id: str,
    ) -> SandboxResult:
        if not self._target:
            return SandboxResult(
                exit_code=1,
                stdout="",
                stderr="VEKTOR_SANDBOX_SSH_TARGET is empty.",
            )
        slug = _tenant_slug(tenant_id)
        # The remote host is shared, so the command runs inside that tenant's directory:
        # `cd` into it before the operator's command starts.
        script = f"mkdir -p {_SSH_ROOT}/{slug} && cd {_SSH_ROOT}/{slug} && {command}"
        cmd = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            self._target,
            script,
        ]
        return await _exec_subprocess(cmd, timeout_seconds=timeout_seconds)


async def _exec_subprocess(cmd: list[str], *, timeout_seconds: float) -> SandboxResult:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        return SandboxResult(exit_code=127, stdout="", stderr=str(exc))

    try:
        raw_out, raw_err = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
        return SandboxResult(
            exit_code=proc.returncode or 0,
            stdout=raw_out.decode("utf-8", errors="replace")[:_MAX_OUTPUT_CHARS],
            stderr=raw_err.decode("utf-8", errors="replace")[:_MAX_OUTPUT_CHARS],
            timed_out=False,
        )
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return SandboxResult(
            exit_code=124,
            stdout="",
            stderr=f"Command timed out after {timeout_seconds}s.",
            timed_out=True,
        )


def build_sandbox_backend(settings: Any) -> SandboxBackend:
    """Build the configured SandboxBackend from application Settings."""
    mode = getattr(settings, "sandbox_backend", "disabled")
    if mode == "docker":
        return DockerSandbox(
            image=getattr(settings, "sandbox_docker_image", "python:3.12-slim"),
            workspace_dir=getattr(settings, "sandbox_workspace_dir", "./sandbox_workspace"),
        )
    if mode == "ssh":
        return SSHSandbox(target=getattr(settings, "sandbox_ssh_target", "") or "")
    return DisabledSandbox()

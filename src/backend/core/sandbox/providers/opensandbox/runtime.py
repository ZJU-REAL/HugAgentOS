"""OpenSandbox execution environment, launch commands and SDK file helpers."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from core.sandbox.errors import SandboxError, SandboxNotFoundError

logger = logging.getLogger(__name__)


def raise_sandbox_http_error(
    resp: Any,
    sandbox_id: str,
    action: str,
    *,
    include_body: bool = True,
) -> None:
    """Raise SandboxNotFoundError on missing container 404 or SandboxError on >=400."""
    if resp.status_code == 404:
        try:
            code = resp.json().get("code")
        except (ValueError, AttributeError):
            code = None
        if code == "DOCKER::SANDBOX_NOT_FOUND":
            raise SandboxNotFoundError(f"sandbox {sandbox_id} no longer exists")
    if resp.status_code >= 400:
        detail = f" {resp.text[:300]}" if include_body else ""
        raise SandboxError(f"{action}: HTTP {resp.status_code}{detail}")


async def run_as_root(sbx: Any, cmd: str, timeout_s: int) -> Any:
    """Run a bounded maintenance command under execd's own identity, which is root."""
    from opensandbox.models.execd import RunCommandOpts

    return await asyncio.wait_for(
        sbx.commands.run(cmd, opts=RunCommandOpts(timeout=timedelta(seconds=timeout_s))),
        timeout=timeout_s + 5,
    )


async def write_file(sbx: Any, path: str, content: Any, layout: Any) -> None:
    """Write a file into the sandbox, then hand the paths it created back to the run user.

    execd's files API always writes as root, so new parent dirs come out root:root 755
    and user code later fails with EACCES writing next to them. Every write into the
    sandbox goes through here. Which paths are handed back is decided by
    core/sandbox/ownership.py from the session layout; a miss is fixed at the next delivery.
    """
    from core.sandbox.ownership import claim_command

    await sbx.files.write_file(path, content)
    cmd = claim_command(path, layout)
    if not cmd:
        return
    try:
        await run_as_root(sbx, cmd, 5)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[opensandbox] 归还 %s 的属主失败（继续，下次交付时修正）: %r", path, exc)


def sandbox_lock(sandbox: Any, attr: str) -> asyncio.Lock:
    """Per-sandbox asyncio lock stored on the SDK sandbox object."""
    lock = getattr(sandbox, attr, None)
    if lock is None:
        lock = asyncio.Lock()
        setattr(sandbox, attr, lock)
    return lock


def _join_logs(parts: list) -> str:
    """Join execd StreamItem lines, restoring newline boundaries without doubling blank lines."""
    if not parts:
        return ""
    out = []
    for p in parts:
        text = getattr(p, "text", None)
        if text is None:
            text = str(p)
        out.append(text if text.endswith("\n") else text + "\n")
    return "".join(out)

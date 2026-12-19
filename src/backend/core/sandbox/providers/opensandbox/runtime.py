"""OpenSandbox execution environment, launch commands and SDK file helpers."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from pathlib import PurePosixPath
from shlex import quote as shell_escape
from typing import Any

from core.sandbox.constants import SANDBOX_RUN_GID, SANDBOX_RUN_UID
from core.sandbox.errors import SandboxError, SandboxNotFoundError
from core.sandbox.workspace.paths import WORKSPACE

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


async def write_file(sbx: Any, path: str, content: Any) -> None:
    """Write a file into the sandbox and chown newly created workspace paths to the run user."""
    await sbx.files.write_file(path, content)
    prefix = WORKSPACE.rstrip("/") + "/"
    cur = PurePosixPath(path)
    targets = []
    while cur.as_posix().startswith(prefix):
        targets.append(shell_escape(cur.as_posix()))
        cur = cur.parent
    if not targets:
        return
    cmd = f"chown {SANDBOX_RUN_UID}:{SANDBOX_RUN_GID} -- {' '.join(targets)}"
    try:
        from opensandbox.models.execd import RunCommandOpts

        await asyncio.wait_for(
            sbx.commands.run(cmd, opts=RunCommandOpts(timeout=timedelta(seconds=5))),
            timeout=10,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[opensandbox] chown %s 失败（继续）: %r", path, exc)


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

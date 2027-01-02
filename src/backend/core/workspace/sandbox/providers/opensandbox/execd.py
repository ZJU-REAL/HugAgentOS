"""execd, the command service inside every OpenSandbox sandbox: access, commands, files, route.

execd runs commands as root for whoever can reach its port, and sandboxes share a container
network, so each sandbox has its own access token. The token is derived from the controller key
and the sandbox's admission token, which the controller keeps as metadata: any worker can
derive it again, nothing is stored, and one sandbox's token opens no other sandbox.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
from collections import OrderedDict
from datetime import timedelta
from typing import Any, Mapping, Optional

import httpx
from core.workspace.sandbox.constants import (
    ADMISSION_TOKEN_KEY,
    EXECD_TOKEN_ENV,
    EXECD_TOKEN_HEADER,
)
from core.workspace.sandbox.errors import SandboxConnectError
from core.workspace.sandbox.ownership import WorkspaceLayout, claim_command

logger = logging.getLogger(__name__)

_SERVICES = (
    "_command_service",
    "_filesystem_service",
    "_health_service",
    "_metrics_service",
    "_isolated_service",
)
# Admission tokens never change during a sandbox's life. Bounded: an evicted entry is read again.
_ADMISSION_CACHE_MAX = 2048
_admissions: OrderedDict[tuple[str, str], str] = OrderedDict()


def authorize(config: Any, metadata: Mapping[str, str]) -> dict[str, str]:
    """Let ``config`` call the sandbox carrying ``metadata``; returns the sandbox's own env."""
    admission = metadata.get(ADMISSION_TOKEN_KEY)
    if not admission:
        return {}  # created outside the admission ledger, so it was given no token
    key = config.get_api_key()
    if not key:
        raise SandboxConnectError(
            "未配置 OPENSANDBOX_API_KEY：沙箱访问令牌由它派生，请设为随机值（openssl rand -hex 32）"
        )
    token = hmac.new(key.encode(), f"execd:{admission}".encode(), hashlib.sha256).hexdigest()
    config.headers = {**config.headers, EXECD_TOKEN_HEADER: token}
    return {EXECD_TOKEN_ENV: token}


async def connect(
    sandbox_id: str, config: Any, *, metadata: Optional[Mapping[str, str]] = None, **options: Any
) -> Any:
    """``Sandbox.connect`` with the sandbox's token; ``metadata`` saves a controller read."""
    from opensandbox import Sandbox, SandboxManager

    sandbox_id = str(sandbox_id)
    cache_key = (config.get_base_url(), sandbox_id)
    if metadata is None:
        known = _admissions.get(cache_key)
        if known is not None:
            metadata = {ADMISSION_TOKEN_KEY: known}
        else:
            manager = await SandboxManager.create(config)
            try:
                metadata = (await manager.get_sandbox_info(sandbox_id)).metadata or {}
            finally:
                await manager.close()
    authorize(config, metadata)
    if metadata.get(ADMISSION_TOKEN_KEY):
        _admissions[cache_key] = metadata[ADMISSION_TOKEN_KEY]
        _admissions.move_to_end(cache_key)
        if len(_admissions) > _ADMISSION_CACHE_MAX:
            _admissions.popitem(last=False)
    return await Sandbox.connect(sandbox_id, connection_config=config, **options)


async def run_as_root(sbx: Any, cmd: str, timeout_s: int) -> Any:
    """Run a bounded maintenance command under execd's own identity, which is root."""
    from opensandbox.models.execd import RunCommandOpts

    return await asyncio.wait_for(
        sbx.commands.run(cmd, opts=RunCommandOpts(timeout=timedelta(seconds=timeout_s))),
        timeout=timeout_s + 5,
    )


async def write_files(sbx: Any, files: Mapping[str, Any], layout: WorkspaceLayout) -> None:
    """Write files into the sandbox, then hand the paths they created back to the run user.

    execd's files API always writes as root, so new parent dirs come out root:root 755
    and user code later fails with EACCES writing next to them. Every write into the
    sandbox goes through here. Which paths are handed back is decided by
    core/workspace/sandbox/ownership.py from the session layout; a miss is fixed at the next delivery.
    """
    if not files:
        return

    async def write(path: str) -> BaseException | None:
        try:
            await sbx.files.write_file(path, files[path])
        except Exception as exc:  # noqa: BLE001 - raised below, once ownership is right
            return exc

    # The first write creates the directories the others usually share.
    first, *others = files
    written = [await write(first), *await asyncio.gather(*map(write, others))]
    # A failed write leaves the others in place, and their owner still has to be right.
    done = [path for path, failure in zip(files, written) if failure is None]
    cmd = claim_command(done, layout)
    if cmd:
        try:
            await run_as_root(sbx, cmd, 5)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[opensandbox] 归还 %s 的属主失败（继续，下次交付时修正）: %r", done, exc
            )
    for failure in written:
        if failure is not None:
            raise failure


def sandbox_lock(sandbox: Any, attr: str) -> asyncio.Lock:
    """Per-sandbox asyncio lock stored on the SDK sandbox object."""
    lock = getattr(sandbox, attr, None)
    if lock is None:
        lock = asyncio.Lock()
        setattr(sandbox, attr, lock)
    return lock


def joined_output(result: Any, stream: str) -> str:
    """One stream of a finished command as text.

    execd reports lines without their newline; boundaries are restored without doubling
    the newline of a line that kept it.
    """
    lines = getattr(getattr(result, "logs", None), stream, None) or ()
    texts = (str(line) if getattr(line, "text", None) is None else line.text for line in lines)
    return "".join(text if text.endswith("\n") else text + "\n" for text in texts)


async def finish_accounting(action: Any) -> Any:
    """Complete local accounting before propagating caller cancellation."""
    task = asyncio.ensure_future(action)
    cancellation = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancellation = exc
    result = task.result()
    if cancellation is not None:
        raise cancellation
    return result


def repoint_execd_clients(sandbox: Any, endpoint: str) -> bool:
    """Switch all supported execd clients together, or leave the proxy intact."""
    changes: list[tuple[Any, str, Any, Any]] = []
    seen: set[tuple[int, str]] = set()

    def add(obj: Any, name: str, value: Any) -> None:
        key = (id(obj), name)
        if key not in seen:
            seen.add(key)
            changes.append((obj, name, getattr(obj, name), value))

    try:
        from opensandbox._httpx import build_async_redirect_event_hooks

        for name in _SERVICES:
            service = getattr(sandbox, name, None)
            if service is None:
                continue
            ep = getattr(service, "execd_endpoint", None)
            if ep is None or service.connection_config.protocol != "http":
                return False
            client = service._httpx_client
            generated = getattr(service, "_client", None)
            if not isinstance(client, httpx.AsyncClient):
                return False
            if generated is not None and generated.get_async_httpx_client() is not client:
                return False
            url = f"http://{endpoint}"
            add(ep, "endpoint", endpoint)
            add(client, "base_url", httpx.URL(url + "/"))
            # The SDK drops the access token from requests that leave the origin a client was
            # built for, so the new origin has to be told to every client of the service.
            for http in (client, getattr(service, "_sse_client", None)):
                if http is not None:
                    hooks = build_async_redirect_event_hooks(
                        url, service.connection_config.event_hooks
                    )
                    add(http, "event_hooks", hooks)
            if generated is not None:
                add(generated, "_base_url", url)
            elif name != "_isolated_service":
                return False
    except (AttributeError, ImportError):
        logger.warning("[opensandbox] unsupported SDK execd client layout; keeping proxy")
        return False
    if not changes:
        return False
    applied = []
    try:
        for obj, name, old, new in changes:
            setattr(obj, name, new)
            applied.append((obj, name, old))
    except Exception:
        for obj, name, old in reversed(applied):
            setattr(obj, name, old)
        logger.warning("[opensandbox] execd route update failed; restored proxy", exc_info=True)
        return False
    return True

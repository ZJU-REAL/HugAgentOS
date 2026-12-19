"""Shared Cube ephemeral-sandbox credential injection helpers."""

from __future__ import annotations

import base64
import io
import logging
import tarfile
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)


def pack_tar_b64(members: Sequence[Tuple[Path, str]]) -> str:
    """Pack ``(host_path, arcname)`` pairs into an ASCII base64 tar archive."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for src, arcname in members:
            tar.add(str(src), arcname=arcname)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class BaseCubeCredentials:
    """One-time per-sandbox credential bootstrapper for Cube MicroVMs."""

    def __init__(self, request_timeout: float):
        self._request_timeout_s = request_timeout
        self._bootstrapped: set[str] = set()

    async def _run_once(
        self,
        sbx: Any,
        user_id: str,
        *,
        label: str,
        inject_fn: Callable[[Any, str], Awaitable[bool]],
    ) -> None:
        sid = getattr(sbx, "sandbox_id", None)
        if not sid or sid in self._bootstrapped:
            return
        self._bootstrapped.add(sid)
        try:
            injected = await inject_fn(sbx, user_id)
            if injected:
                logger.info("[cube] 已为 user=%s 注入%s到 sandbox=%s", user_id, label, sid)
        except Exception as exc:  # noqa: BLE001
            self._bootstrapped.discard(sid)
            logger.warning(
                "[cube] 注入%s失败 user=%s sandbox=%s: %s",
                label,
                user_id,
                sid,
                str(exc)[:160],
            )

    async def _run_root(
        self,
        sbx: Any,
        command: str,
        *,
        timeout: int = 60,
        envs: Optional[Dict[str, str]] = None,
    ) -> Any:
        kwargs: Dict[str, Any] = {
            "user": "root",
            "timeout": timeout,
            "request_timeout": timeout + self._request_timeout_s,
        }
        if envs is not None:
            kwargs["envs"] = envs
        return await sbx.commands.run(command, **kwargs)

"""Integration-owned ephemeral sandbox credential handling."""

from __future__ import annotations

import base64
import glob
import io
import logging
import tarfile
from pathlib import Path
from typing import Any, Optional

from integrations.cli_connection.cube_credentials import BaseCubeCredentials, pack_tar_b64

logger = logging.getLogger(__name__)


class CubeCredentials(BaseCubeCredentials):
    _YIDA_STATE_GLOB = ".cache/*.json"
    _YIDA_STATE_MAX_B64 = 1024 * 1024

    def __init__(self, request_timeout):
        super().__init__(request_timeout)
        self._yida_bootstrapped = self._bootstrapped

    def _build_yida_state_b64(self, user_id: str) -> Optional[str]:
        from integrations.yida.storage import yida_workspace_dir

        ws = yida_workspace_dir(user_id)
        paths = sorted(glob.glob(str(ws / ".cache" / "*.json")))
        if not paths:
            return None
        return pack_tar_b64([(Path(p), f".cache/{Path(p).name}") for p in paths])

    async def ensure(self, sbx: Any, user_id: str) -> None:
        async def _inject(sandbox: Any, uid: str) -> bool:
            from integrations.yida.constants import YIDA_WORKSPACE_MOUNT

            bundle = self._build_yida_state_b64(uid)
            if not bundle:
                await self._run_root(sandbox, f"mkdir -p {YIDA_WORKSPACE_MOUNT}", timeout=30)
                return False
            await sandbox.files.write("/tmp/.yida-state.tar.b64", bundle)
            await self._run_root(
                sandbox,
                f"mkdir -p {YIDA_WORKSPACE_MOUNT} && "
                f"base64 -d /tmp/.yida-state.tar.b64 | tar -xf - -C {YIDA_WORKSPACE_MOUNT} && "
                f"chmod -R go-rwx {YIDA_WORKSPACE_MOUNT}/.cache 2>/dev/null; "
                "rm -f /tmp/.yida-state.tar.b64",
            )
            return True

        await self._run_once(sbx, user_id, label="宜搭登录态", inject_fn=_inject)

    @staticmethod
    def extract_state(raw_b64: str, dest_ws: Path) -> int:
        """Safely extract the base64 tar sent back from the sandbox into the host working directory."""
        data = base64.b64decode(raw_b64)
        count = 0
        with tarfile.open(fileobj=io.BytesIO(data), mode="r") as tar:
            for m in tar.getmembers():
                name = m.name
                while name.startswith("./"):
                    name = name[2:]
                base = name[len(".cache/"):]
                if (
                    not m.isreg()
                    or not name.startswith(".cache/")
                    or "/" in base
                    or not base.endswith(".json")
                ):
                    continue
                f = tar.extractfile(m)
                if f is None:
                    continue
                target = dest_ws / ".cache" / base
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(f.read())
                try:
                    target.chmod(0o600)
                except OSError:
                    pass
                count += 1
        return count

    async def persist(self, sbx: Any, user_id: str) -> None:
        try:
            from integrations.yida.constants import YIDA_WORKSPACE_MOUNT
            from integrations.yida.storage import yida_workspace_dir

            res = await self._run_root(
                sbx,
                f"cd {YIDA_WORKSPACE_MOUNT} 2>/dev/null && "
                f"ls {self._YIDA_STATE_GLOB} >/dev/null 2>&1 && "
                f"tar -cf - {self._YIDA_STATE_GLOB} | base64 -w0 || true",
                timeout=30,
            )
            raw = (getattr(res, "stdout", "") or "").strip()
            if not raw or len(raw) > self._YIDA_STATE_MAX_B64:
                return
            n = self.extract_state(raw, yida_workspace_dir(user_id))
            if n:
                logger.debug("[cube] 已回传宜搭登录态 user=%s files=%d", user_id, n)
        except Exception as e:  # noqa: BLE001
            logger.warning("[cube] 回传宜搭登录态失败 user=%s: %s", user_id, str(e)[:160])

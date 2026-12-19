"""Integration-owned ephemeral sandbox credential handling."""

from __future__ import annotations

import glob
from pathlib import Path
from typing import Any, Optional

from integrations.cli_connection.cube_credentials import BaseCubeCredentials, pack_tar_b64


class CubeCredentials(BaseCubeCredentials):
    def __init__(self, request_timeout):
        super().__init__(request_timeout)
        self._lark_bootstrapped = self._bootstrapped

    def _build_lark_bundle_b64(self, user_id: str) -> Optional[str]:
        from integrations.lark.storage import lark_home_dir

        home = lark_home_dir(user_id)
        cfg = home / ".lark-cli" / "config.json"
        if not cfg.exists():
            return None
        store = home / ".local" / "share" / "lark-cli"
        members: list[tuple[Path, str]] = [(cfg, ".lark-cli/config.json")]
        master = store / "master.key"
        if master.exists():
            members.append((master, ".local/share/lark-cli/master.key"))
        for pattern in ("appsecret_*.enc", "cli_*_ou_*.enc"):
            for path_str in glob.glob(str(store / pattern)):
                p = Path(path_str)
                members.append((p, f".local/share/lark-cli/{p.name}"))
        return pack_tar_b64(members)

    async def ensure(self, sbx: Any, user_id: str) -> None:
        async def _inject(sandbox: Any, uid: str) -> bool:
            bundle = self._build_lark_bundle_b64(uid)
            if not bundle:
                return False
            await sandbox.files.write("/tmp/.lark-bundle.tar.b64", bundle)
            await self._run_root(
                sandbox,
                "base64 -d /tmp/.lark-bundle.tar.b64 | tar -xf - -C /root && "
                "chmod -R go-rwx /root/.lark-cli /root/.local/share/lark-cli 2>/dev/null; "
                "rm -f /tmp/.lark-bundle.tar.b64",
            )
            return True

        await self._run_once(sbx, user_id, label="飞书凭据", inject_fn=_inject)

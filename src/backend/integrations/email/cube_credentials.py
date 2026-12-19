"""Integration-owned ephemeral sandbox credential handling."""

from __future__ import annotations

import base64
from typing import Any

from integrations.cli_connection.cube_credentials import BaseCubeCredentials


class CubeCredentials(BaseCubeCredentials):
    def __init__(self, request_timeout):
        super().__init__(request_timeout)
        self._email_bootstrapped = self._bootstrapped

    async def ensure(self, sbx: Any, user_id: str) -> None:
        async def _inject(sandbox: Any, uid: str) -> bool:
            from integrations.email.service import get_email_config_bundle

            bundle = get_email_config_bundle(uid)
            if not bundle:
                return False
            content = base64.b64decode(bundle).decode("utf-8")
            await sandbox.files.write("/root/.config/himalaya/config.toml", content)
            await self._run_root(
                sandbox,
                "chmod 600 /root/.config/himalaya/config.toml 2>/dev/null || true",
                timeout=30,
            )
            return True

        await self._run_once(sbx, user_id, label="邮箱凭据", inject_fn=_inject)

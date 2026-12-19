"""Integration-owned ephemeral sandbox credential handling."""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

from core.db.threads import run_db, run_in_session
from integrations.cli_connection.cube_credentials import BaseCubeCredentials

logger = logging.getLogger(__name__)


class CubeCredentials(BaseCubeCredentials):
    _DINGTALK_BUNDLE_TTL_S = 30.0

    def __init__(self, request_timeout):
        super().__init__(request_timeout)
        self._dingtalk_bootstrapped = self._bootstrapped
        self._dingtalk_bundle_cache: dict[str, tuple[str, float]] = {}

    async def _export_live_dingtalk_bundle(self, user_id: str) -> Optional[str]:
        now = time.monotonic()
        cached = self._dingtalk_bundle_cache.get(user_id)
        if cached and now - cached[1] < self._DINGTALK_BUNDLE_TTL_S:
            return cached[0]
        try:
            from integrations.dingtalk.service import _run_dws

            out, _, rc = await _run_dws(user_id, ["auth", "export", "--base64"], timeout=30)
        except Exception as e:  # noqa: BLE001
            logger.info("[cube] 现导出钉钉凭据失败 user=%s: %s", user_id, str(e)[:120])
            return None
        bundle = out.strip() if rc == 0 else ""
        if not bundle:
            return None
        self._dingtalk_bundle_cache[user_id] = (bundle, now)
        return bundle

    async def _get_dingtalk_bundle(self, user_id: str) -> Optional[str]:
        try:
            from integrations.dingtalk.repository import DingTalkConnectionRepository
            from integrations.dingtalk.service import mark_login_expired, verify_and_refresh

            rec = await run_in_session(lambda db: DingTalkConnectionRepository(db).get(user_id))
            if not rec or rec.status != "connected":
                return None
            verdict = await verify_and_refresh(user_id)
            if verdict == "invalid":
                await run_db(mark_login_expired, user_id)
                logger.info("[cube] 钉钉凭据已失效，置 disconnected user=%s", user_id)
                return None
            fresh = await self._export_live_dingtalk_bundle(user_id)
            if fresh:
                return fresh
            return (rec.auth_bundle or None) if verdict == "unknown" else None
        except Exception as e:  # noqa: BLE001
            logger.warning("[cube] 读钉钉凭据包失败 user=%s: %s", user_id, str(e)[:120])
            return None

    async def ensure(self, sbx: Any, user_id: str) -> None:
        async def _inject(sandbox: Any, uid: str) -> bool:
            bundle = await self._get_dingtalk_bundle(uid)
            if not bundle:
                return False
            from integrations.dingtalk.environment import dws_extra_envs

            await sandbox.files.write("/tmp/.dws-bundle.b64", bundle)
            await self._run_root(
                sandbox,
                "dws auth import --base64 -i /tmp/.dws-bundle.b64 --force "
                "2>/dev/null; rm -f /tmp/.dws-bundle.b64",
                envs=dws_extra_envs() or None,
            )
            return True

        await self._run_once(sbx, user_id, label="钉钉凭据", inject_fn=_inject)

"""Lark connection service: status, app setup, per-user device login and disconnect."""

from __future__ import annotations

import asyncio
import logging
import shutil
from typing import Any, Dict

from core.infra.time import utc_now
from integrations.cli_connection.service import (
    CliConnectionService,
    build_device_status_dict,
    cancel_login_task,
    wait_until,
)
from integrations.cli_connection.storage import purge_user_cache
from integrations.lark import (
    configuration as lark_configuration,
    login as lark_login,
    parsing as lark_parsing,
    process as lark_process,
    state as lark_state,
    storage as lark_storage,
)
from integrations.lark.constants import CLEAR_LOGIN, DEFAULT_LOGIN_ARGS, EXPIRED_ERROR
from integrations.lark.repository import LarkConnectionRepository

logger = logging.getLogger(__name__)

_IDENTITY_FIELDS = {
    "lark_open_id": "lark_open_id",
    "lark_name": "lark_name",
    "tenant_key": "tenant_key",
}


class LarkService(CliConnectionService):
    """Connection state lives in the repository; every access is its own short session."""

    repo_cls = LarkConnectionRepository

    def status_dict(self, record) -> Dict[str, Any]:
        return build_device_status_dict(record, identity_fields=_IDENTITY_FIELDS, log_tag="lark")

    async def probe_status(self, user_id: str) -> Dict[str, Any]:
        return await self.reconcile_probe_status(
            user_id,
            verify_fn=lark_login.verify_and_refresh,
            expired_error=EXPIRED_ERROR,
            active_tasks=lark_state.LOGIN_TASKS,
        )

    async def start_device_login(self, user_id: str) -> Dict[str, Any]:
        await self.repo.ensure(user_id)
        cancel_login_task(lark_state.LOGIN_TASKS, user_id)

        cfg_err = await lark_configuration.ensure_app_config(user_id)
        if cfg_err:
            await self.repo.update(user_id, {"status": "error", **CLEAR_LOGIN, "last_error": cfg_err})
            return self.status_dict(await self.repo.get(user_id))

        out, err, rc = await lark_process.run_lark(user_id, DEFAULT_LOGIN_ARGS, timeout=40)
        dev = lark_parsing.parse_device_login(out)
        if rc != 0 or not (dev.get("verification_url") or dev.get("verification_url_complete")):
            tail = ((err or out or "").strip())[-200:]
            await self.repo.update(user_id, {
                "status": "error", **CLEAR_LOGIN,
                "last_error": f"发起扫码登录失败，请重试。{('详情: ' + tail) if tail else ''}",
            })
            return self.status_dict(await self.repo.get(user_id))

        await self.repo.update(user_id, {
            "status": "pending",
            "login_verification_url": dev.get("verification_url"),
            "login_verification_url_complete": dev.get("verification_url_complete"),
            "login_user_code": dev.get("user_code"),
            "login_device_code": dev.get("device_code"),
            "login_started_at": utc_now(),
            "last_error": None,
        })
        if dev.get("device_code"):
            lark_state.LOGIN_TASKS[user_id] = asyncio.create_task(
                lark_login.device_complete_flow(user_id, dev["device_code"])
            )
        return self.status_dict(await self.repo.get(user_id))

    async def poll_login(self, user_id: str) -> Dict[str, Any]:
        record = await self._fresh(user_id)
        if record.status == "pending" and user_id not in lark_state.LOGIN_TASKS:
            if record.login_device_code:
                lark_state.LOGIN_TASKS[user_id] = asyncio.create_task(
                    lark_login.device_complete_flow(user_id, record.login_device_code)
                )
            else:
                out, _, _ = await lark_process.run_lark(user_id, ["auth", "status"], timeout=20)
                if lark_parsing.is_authenticated(out):
                    await self.repo.update(user_id, await lark_login.build_connected_update(user_id))
                    record = await self.repo.get(user_id)
        return self.status_dict(record)

    async def disconnect(self, user_id: str) -> Dict[str, Any]:
        cancel_login_task(lark_state.LOGIN_TASKS, user_id)
        await lark_process.run_lark(user_id, ["auth", "logout"], timeout=30)
        purge_user_cache(lark_storage.lark_cache_dir, user_id, log_tag="lark")
        await self.repo.update(user_id, {
            "status": "disconnected",
            "lark_open_id": None, "lark_name": None, "tenant_key": None,
            "granted_scopes": [], **CLEAR_LOGIN,
            "auth_bundle": None, "last_error": None,
        })
        return self.status_dict(await self.repo.get(user_id))

    def get_app_status(self) -> Dict[str, Any]:
        return lark_configuration.app_status_dict()

    async def start_app_init(self) -> Dict[str, Any]:
        if lark_configuration.app_configured():
            return lark_configuration.app_status_dict()
        if lark_state.APP_INIT_TASK is not None and not lark_state.APP_INIT_TASK.done():
            return lark_configuration.app_status_dict()
        lark_state.app_init_state.update({
            "status": "pending", "verification_url": None, "qr_data_uri": None, "error": None
        })
        lark_state.APP_INIT_TASK = asyncio.create_task(lark_configuration.app_init_flow())

        async def _ready() -> bool:
            return bool(
                lark_state.app_init_state.get("verification_url")
                or lark_state.app_init_state.get("status") in ("configured", "error")
            )

        await wait_until(_ready)
        return lark_configuration.app_status_dict()

    async def reset_app(self) -> Dict[str, Any]:
        if lark_state.APP_INIT_TASK is not None and not lark_state.APP_INIT_TASK.done():
            lark_state.APP_INIT_TASK.cancel()
            lark_state.APP_INIT_TASK = None
        try:
            await asyncio.to_thread(shutil.rmtree, lark_storage.lark_app_home_dir(), ignore_errors=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[lark] reset app home failed: %s", exc)
        lark_state.app_init_state.update({
            "status": "idle", "verification_url": None, "qr_data_uri": None, "error": None
        })
        return lark_configuration.app_status_dict()

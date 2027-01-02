"""DingTalk account connection service (dingtalk skill / dws CLI)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Tuple

from core.foundation.db.threads import run_db
from core.foundation.infra.host_os.proc import no_window_kwargs
from core.foundation.infra.time import utc_now
from integrations.cli_connection.repository import update_connection_in_session
from integrations.cli_connection.service import (
    CliConnectionService,
    build_device_status_dict,
    cancel_login_task,
    forget_login_task,
    wait_until,
)
from integrations.cli_connection.storage import build_isolated_home_env, purge_user_cache
from integrations.cli_process import run_cli
from integrations.dingtalk import parsing as dingtalk_parsing
from integrations.dingtalk import storage as dingtalk_storage
from integrations.dingtalk.repository import DingTalkConnectionRepository

logger = logging.getLogger(__name__)

_LOGIN_TASKS: "dict[str, asyncio.Task]" = {}
_DWS_BIN = "dws"
_CLEAR_LOGIN: Dict[str, Any] = {
    "login_verification_url": None,
    "login_verification_url_complete": None,
    "login_user_code": None,
}
_EXPIRED_ERROR = "钉钉登录已失效（令牌被刷新或过期），请到设置页重新连接钉钉"
_AUTH_FAIL_REASONS = {
    "not_authenticated",
    "token_expired",
    "invalid_grant",
    "refresh_failed",
    "unauthorized",
    "login_required",
}
_IDENTITY_FIELDS = ("dingtalk_user_id", "dingtalk_name", "corp_id")


def _dws_env(user_id: str) -> Dict[str, str]:
    from integrations.dingtalk.environment import dws_extra_envs

    return build_isolated_home_env(
        dingtalk_storage.dws_home_dir(user_id),
        extra_envs=dws_extra_envs(),
        log_tag="dingtalk",
    )


async def _run_dws(user_id: str, args: List[str], timeout: int = 40) -> Tuple[str, str, int]:
    return await run_cli(_DWS_BIN, args, env=_dws_env(user_id), timeout=timeout, label="dws")


def may_run_dws(user_id: str) -> bool:
    """False only when the user certainly has no DingTalk login: never connected, or disconnected."""
    from core.foundation.db.engine import SessionLocal

    try:
        with SessionLocal() as db:
            record = DingTalkConnectionRepository(db).get(user_id)
            return record is not None and record.status != "disconnected"
    except Exception as exc:  # noqa: BLE001 - the CLI itself knows better
        logger.warning("[dingtalk] connection lookup user=%s failed: %s", user_id, exc)
        return True


def _update_connection(user_id: str, data: Dict[str, Any]) -> None:
    update_connection_in_session(DingTalkConnectionRepository, user_id, data, log_tag="dingtalk")


def _update_login(user_id: str, started_at: datetime, data: Dict[str, Any]) -> None:
    """Write a login's progress, only while the row still waits for the login begun at
    ``started_at``: the user may have disconnected or started another one in another process."""
    update_connection_in_session(
        DingTalkConnectionRepository, user_id, data, log_tag="dingtalk",
        when=lambda row: row.status == "pending" and row.login_started_at == started_at,
    )


async def _build_connected_update(user_id: str) -> Dict[str, Any]:
    who, _, _ = await _run_dws(user_id, ["contact", "user", "get-self", "-f", "json"])
    ident = dingtalk_parsing.parse_get_self(who)
    bout, _, brc = await _run_dws(user_id, ["auth", "export", "--base64"], timeout=30)
    return {
        "status": "connected",
        **ident,
        "auth_bundle": bout.strip() if (brc == 0 and bout.strip()) else None,
        **_CLEAR_LOGIN,
        "last_verified_at": utc_now(),
        "last_error": None,
    }


async def verify_and_refresh(user_id: str) -> str:
    """Verify with a real API call whether backend-HOME credentials are valid (valid/invalid/unknown)."""
    out, err, _ = await _run_dws(
        user_id, ["contact", "user", "get-self", "-f", "json"], timeout=25
    )
    blob = (out or "").strip() or (err or "").strip()
    if not blob:
        return "unknown"
    try:
        data = json.loads(blob)
    except (ValueError, TypeError):
        return "unknown"
    if isinstance(data, dict):
        errobj = data.get("error")
        if isinstance(errobj, dict):
            category = str(errobj.get("category", "")).lower()
            reason = str(errobj.get("reason", "")).lower()
            if category == "auth" or reason in _AUTH_FAIL_REASONS:
                return "invalid"
            return "unknown"
    ident = dingtalk_parsing.parse_get_self(blob)
    if ident.get("dingtalk_user_id") or ident.get("dingtalk_name"):
        return "valid"
    return "unknown"


def mark_login_expired(user_id: str) -> None:
    _update_connection(
        user_id, {"status": "disconnected", **_CLEAR_LOGIN, "last_error": _EXPIRED_ERROR}
    )


async def _device_login_flow(user_id: str, started_at: datetime) -> None:
    try:
        proc = await asyncio.create_subprocess_exec(
            _DWS_BIN, "auth", "login", "--device", "--force",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=_dws_env(user_id),
            **no_window_kwargs(),
        )
    except FileNotFoundError:
        await run_db(_update_login, user_id, started_at, {"status": "error", "last_error": "后端未安装 dws"})
        return

    buf = ""
    pushed = False
    try:
        while True:
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=600)
            except asyncio.TimeoutError:
                break
            if not line:
                break
            buf += line.decode("utf-8", "replace")
            if not pushed:
                u, c, comp = dingtalk_parsing.parse_device_login_output(buf)
                box_done = ("过期" in buf) or ("expire" in buf.lower()) or (u and c)
                if box_done and (u or c):
                    await run_db(_update_login, user_id, started_at, {
                        "status": "pending",
                        "login_verification_url": u,
                        "login_verification_url_complete": comp,
                        "login_user_code": c,
                        "last_error": None,
                    })
                    pushed = True
        await asyncio.wait_for(proc.wait(), timeout=30)
    except asyncio.CancelledError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("[dingtalk] device login stream failed user=%s: %s", user_id, exc)
        await run_db(_update_login, user_id, started_at, {"status": "error", "last_error": f"登录流异常: {exc}"})
        return
    finally:
        forget_login_task(_LOGIN_TASKS, user_id)

    out, _, _ = await _run_dws(user_id, ["auth", "status", "-f", "json"])
    if not dingtalk_parsing.parse_auth_status(out):
        tail = buf.strip()[-400:]
        await run_db(_update_login, user_id, started_at, {
            "status": "error",
            **_CLEAR_LOGIN,
            "last_error": f"授权未完成或已过期，请重试。{('详情: ' + tail) if tail else ''}",
        })
        return
    await run_db(_update_login, user_id, started_at, await _build_connected_update(user_id))


class DingTalkService(CliConnectionService):
    """Connection state lives in the repository; every access is its own short session."""

    repo_cls = DingTalkConnectionRepository

    def status_dict(self, record) -> Dict[str, Any]:
        return build_device_status_dict(
            record, identity_fields=_IDENTITY_FIELDS, log_tag="dingtalk"
        )

    async def probe_status(self, user_id: str) -> Dict[str, Any]:
        return await self.reconcile_probe_status(
            user_id,
            verify_fn=verify_and_refresh,
            expired_error=_EXPIRED_ERROR,
            active_tasks=_LOGIN_TASKS,
        )

    async def start_device_login(self, user_id: str) -> Dict[str, Any]:
        await self.repo.ensure(user_id)
        cancel_login_task(_LOGIN_TASKS, user_id)
        started_at = utc_now()
        await self.repo.update(user_id, {
            "status": "pending",
            **_CLEAR_LOGIN,
            "login_started_at": started_at,
            "last_error": None,
        })
        _LOGIN_TASKS[user_id] = asyncio.create_task(_device_login_flow(user_id, started_at))

        async def _ready() -> bool:
            rec = await self._fresh(user_id)
            return bool(rec.login_verification_url or rec.status in ("connected", "error"))

        await wait_until(_ready)
        return self.status_dict(await self._fresh(user_id))

    async def poll_login(self, user_id: str) -> Dict[str, Any]:
        record = await self._fresh(user_id)
        if record.status == "pending" and user_id not in _LOGIN_TASKS:
            out, _, _ = await _run_dws(user_id, ["auth", "status", "-f", "json"])
            if dingtalk_parsing.parse_auth_status(out):
                await self.repo.update(user_id, await _build_connected_update(user_id))
                record = await self.repo.get(user_id)
        return self.status_dict(record)

    async def disconnect(self, user_id: str) -> Dict[str, Any]:
        cancel_login_task(_LOGIN_TASKS, user_id)
        await _run_dws(user_id, ["auth", "logout", "-y"], timeout=30)
        purge_user_cache(dingtalk_storage.dws_cache_dir, user_id, log_tag="dingtalk")
        return await self._update_status(user_id, {
            "status": "disconnected",
            **dict.fromkeys(_IDENTITY_FIELDS),
            "granted_scopes": [],
            **_CLEAR_LOGIN,
            "auth_bundle": None,
            "last_error": None,
        })

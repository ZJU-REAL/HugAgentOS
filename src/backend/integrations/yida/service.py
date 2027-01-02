"""Drive the OpenYida OAuth device flow from the account connection panel."""
from __future__ import annotations

import asyncio
import json
import math
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
from uuid import uuid4

from core.foundation.infra.ephemeral import get_ephemeral_state
from core.workspace.sandbox.path_rules.paths import safe_user_id
from integrations.cli_connection.parsing import make_qr_data_uri
from integrations.yida.execution import run_oauth

# Session state is shared between API workers. The lock spans one CLI invocation.
_COMMAND_TIMEOUT = 45
_POLL_WINDOW = 15
_REAUTHORIZE = "宜搭授权已失效，请重新授权。"
_UNAVAILABLE = "暂时无法验证宜搭授权，请稍后重试。"


def _pending_key(user_id: str) -> str:
    return f"yida-oauth:pending:{user_id}"


async def _pending(user_id: str) -> dict | None:
    value = await get_ephemeral_state().get(_pending_key(user_id))
    return json.loads(value) if value else None


@asynccontextmanager
async def _operation(user_id: str, *, wait: bool = False):
    store = get_ephemeral_state()
    key = f"yida-oauth:operation:{user_id}"
    token = uuid4().hex

    async def acquire() -> bool:
        return await store.hold(key, token, ttl=2 * _COMMAND_TIMEOUT)

    acquired = await acquire()
    if wait and not acquired:
        try:
            async with asyncio.timeout(_COMMAND_TIMEOUT):
                while not acquired:
                    await asyncio.sleep(0.25)
                    acquired = await acquire()
        except TimeoutError:
            pass
    try:
        yield acquired
    finally:
        if acquired:
            await store.release(key, token)


def _pending_response(pending: dict) -> dict:
    url = pending["verification_url"]
    return {"status": "pending", "qr_url": url, "qr_data_uri": make_qr_data_uri(url)}


class YidaService:
    async def _run(self, user_id: str, action: str, *arguments: str) -> dict:
        return await run_oauth(user_id, action, *arguments, timeout=_COMMAND_TIMEOUT)

    async def get_status(self, user_id: str) -> dict:
        uid = safe_user_id(user_id)
        if not uid or uid in {".", ".."}:
            return {"status": "disconnected"}
        pending = await _pending(uid)
        if pending:
            return _pending_response(pending)
        return self._present(await self._run(uid, "status"))

    async def probe_status(self, user_id: str) -> dict:
        uid = safe_user_id(user_id)
        if not uid or uid in {".", ".."}:
            return {"status": "disconnected"}
        async with _operation(uid) as acquired:
            if not acquired:
                return await self.get_status(uid)
            pending = await _pending(uid)
            if pending:
                return _pending_response(pending)
            result = await self._run(uid, "probe")
            if result.get("status") == "unavailable":
                # Retain the local identity on temporary failures; the error
                # tells the panel that live verification did not complete.
                status = self._present(await self._run(uid, "status"))
                return {**status, "error": _UNAVAILABLE}
            return self._present(result)

    async def start_login(self, user_id: str) -> dict:
        uid = safe_user_id(user_id)
        if not uid or uid in {".", ".."}:
            return {"status": "error", "error": _UNAVAILABLE}
        async with _operation(uid) as acquired:
            if not acquired:
                pending = await _pending(uid)
                return _pending_response(pending) if pending else self._present({})
            result = await self._run(uid, "start")
            url = result.get("verification_url")
            expires_at = result.get("expires_at")
            if (
                result.get("status") != "device_code_issued"
                or not isinstance(url, str)
                or urlsplit(url).scheme != "https"
                or not urlsplit(url).hostname
                or not isinstance(expires_at, (int, float))
                or expires_at <= time.time() * 1000
            ):
                return self._present({})
            pending = {"verification_url": url, "expires_at": expires_at}
            ttl = math.ceil(expires_at / 1000 - time.time())
            await get_ephemeral_state().put(_pending_key(uid), json.dumps(pending), ttl=max(1, ttl))
            return _pending_response(pending)

    async def poll_login(self, user_id: str) -> dict:
        uid = safe_user_id(user_id)
        if not uid or uid in {".", ".."}:
            return {"status": "disconnected"}
        async with _operation(uid) as acquired:
            pending = await _pending(uid)
            if not pending:
                return await self.get_status(uid)
            if not acquired:
                return _pending_response(pending)
            remaining_ms = math.ceil(pending["expires_at"] - time.time() * 1000)
            if remaining_ms <= 0:
                result = {"status": "device_code_expired"}
            else:
                budget = min(remaining_ms, _POLL_WINDOW * 1000)
                result = await self._run(uid, "poll", str(budget))
            if result.get("status") in {"device_timeout", "unavailable"} and remaining_ms > 0:
                return _pending_response(pending)
            await get_ephemeral_state().drop(_pending_key(uid))
            return self._present(result)

    async def disconnect(self, user_id: str) -> dict:
        uid = safe_user_id(user_id)
        if not uid or uid in {".", ".."}:
            return {"status": "disconnected"}
        async with _operation(uid, wait=True) as acquired:
            if not acquired:
                return {"status": "error", "error": "宜搭授权正在处理，请稍后重试。"}
            result = await self._run(uid, "disconnect")
            if result.get("status") == "disconnected":
                await get_ephemeral_state().drop(_pending_key(uid))
            return self._present(result)

    @staticmethod
    def _present(result: dict) -> dict:
        state = result.get("status")
        if state == "connected":
            return result
        if state == "disconnected":
            return {"status": "disconnected"}
        if state == "reauthorization_required":
            return {"status": state, "error": _REAUTHORIZE}
        if state == "verification_failed":
            return {"status": "error", "error": "宜搭未能验证本次授权，请重新连接。"}
        if state == "device_access_denied":
            return {"status": "error", "error": "钉钉授权已拒绝。"}
        if state in {"device_code_expired", "no_pending_device_code"}:
            return {"status": "error", "error": "授权链接已过期，请重新连接宜搭。"}
        return {"status": "error", "error": _UNAVAILABLE}

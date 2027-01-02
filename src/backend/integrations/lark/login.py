"""Lark device-flow login: liveness probe, background completion task, connection updates."""
from __future__ import annotations

import logging
from typing import Any, Dict

from core.foundation.db.threads import run_db
from core.foundation.infra.time import utc_now
from integrations.lark import parsing as lark_parsing
from integrations.lark import process as lark_process
from integrations.lark import state as lark_state
from integrations.cli_connection.repository import update_connection_in_session
from integrations.cli_connection.service import forget_login_task
from integrations.lark.repository import LarkConnectionRepository
from integrations.lark.constants import AUTH_FAIL_MARKERS, CLEAR_LOGIN

logger = logging.getLogger(__name__)

def _login_failed(user_id: str, device_code: str, data: Dict[str, Any]) -> None:
    """Report a failed login, only while the row still waits for this very device code.

    Every backend process may watch the same login, and an older login keeps being watched after
    the user starts a new one: neither may spoil what the row says now."""
    update_connection_in_session(
        LarkConnectionRepository, user_id, {"status": "error", **CLEAR_LOGIN, **data}, log_tag="lark",
        when=lambda row: row.status == "pending" and row.login_device_code == device_code,
    )


def _login_succeeded(user_id: str, device_code: str, data: Dict[str, Any]) -> bool:
    """Report a completed login. Another process that watched the same code may have reported its
    own failure first; a disconnect or a newer login stands."""
    return update_connection_in_session(
        LarkConnectionRepository, user_id, data, log_tag="lark",
        when=lambda row: row.login_device_code == device_code
        or (row.status == "error" and not row.login_device_code),
    )


def _is_disconnected(user_id: str) -> bool:
    from core.foundation.db.engine import SessionLocal

    with SessionLocal() as db:
        row = LarkConnectionRepository(db).get(user_id)
        return row is not None and row.status == "disconnected"


async def build_connected_update(user_id: str) -> Dict[str, Any]:
    """After successful login, backfill the Lark identity and return the update dict for the ``connected`` state."""
    # No ``--format json``: no shipped lark-cli accepts that flag (1.0.34 has only
    # ``--verify``; 1.0.78 spells it ``--json``), and passing it made every call return a
    # "unknown flag" error instead of the status — which is why lark_open_id / lark_name
    # stayed NULL on every connection row. Bare ``auth status`` already prints JSON on both.
    who, _, _ = await lark_process.run_lark(user_id, ["auth", "status"], timeout=20)
    ident = lark_parsing.parse_lark_identity(who)
    return {
        "status": "connected",
        **ident,
        **CLEAR_LOGIN,
        "last_verified_at": utc_now(),
        "last_error": None,
    }


async def verify_and_refresh(user_id: str) -> str:
    """Real liveness probe: ``auth status --verify`` (validates against the server,
    renewing with the refresh token along the way).
    Returns ``valid`` / ``invalid`` / ``unknown``. Network/timeout etc. draw no
    conclusion (unknown), avoiding misjudgment from a blip."""
    out, err, rc = await lark_process.run_lark(
        user_id, ["auth", "status", "--verify"], timeout=25
    )
    blob = ((out or "") + "\n" + (err or "")).strip()
    if not blob or rc == 124 or rc == 127:
        return "unknown"
    # The structured verdict is authoritative when the CLI gives us one: substring
    # markers are a poor judge here because a *healthy* status payload also carries
    # words like "expiresAt", and an expired one still carries openId/userName.
    state = lark_parsing.parse_user_identity_state(out)
    if state is not None:
        return "valid" if state else "invalid"
    low = blob.lower()
    if any(m in low for m in AUTH_FAIL_MARKERS) or "not authenticated" in low or "not logged in" in low:
        return "invalid"
    if lark_parsing.is_authenticated(out):
        return "valid"
    return "unknown"


async def device_complete_flow(user_id: str, device_code: str) -> None:
    """Backend long-running task: ``auth login --device-code <code>`` polls to
    completion (blocking until authorized/expired), then backfills identity.
    Manages its own DB sessions and exceptions, never raising into the event loop."""
    try:
        out, err, rc = await lark_process.run_lark(
            user_id,
            ["auth", "login", "--device-code", device_code, "--json"],
            timeout=600,
        )
        verdict = lark_parsing.classify_login_result(out, err, rc)
        if verdict == "ok":
            # Confirm login with another status check (fallback when --device-code succeeds but the json has no identity)
            st, _, _ = await lark_process.run_lark(user_id, ["auth", "status"], timeout=20)
            # ``rc == 0`` alone must not win: the CLI can exit 0 without ever storing a
            # user token, and that is how connection rows ended up marked ``connected``
            # with a NULL identity while the sandbox saw no token at all. A *definite*
            # negative from the structured status therefore overrides it; an
            # inconclusive status keeps the old lenient behaviour so unfamiliar CLI
            # output shapes do not start failing valid logins.
            st_state = lark_parsing.parse_user_identity_state(st)
            if st_state is not False and (lark_parsing.is_authenticated(st) or rc == 0):
                stored = await run_db(
                    _login_succeeded, user_id, device_code, await build_connected_update(user_id)
                )
                if not stored and await run_db(_is_disconnected, user_id):
                    # The user disconnected while another process was still waiting for the scan.
                    await lark_process.run_lark(user_id, ["auth", "logout"], timeout=30)
                return
            verdict = "error"
        if verdict == "error":
            tail = ((err or out or "").strip())[-300:]
            message = f"扫码授权未完成或已过期，请重试。{('详情: ' + tail) if tail else ''}"
        else:  # still pending after the CLI timed out → error, so the user can retry
            message = "扫码授权超时，请重新发起连接。"
        await run_db(_login_failed, user_id, device_code, {"last_error": message})
    except Exception as exc:  # noqa: BLE001
        logger.warning("[lark] device complete failed user=%s: %s", user_id, exc)
        await run_db(_login_failed, user_id, device_code, {"last_error": f"登录异常: {exc}"})
    finally:
        forget_login_task(lark_state.LOGIN_TASKS, user_id)

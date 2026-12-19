"""Lark parsing responsibilities."""

from __future__ import annotations

from typing import Any, Dict, Optional

from integrations.cli_connection.parsing import extract_nested_fields, loads_json
from integrations.lark.constants import AUTH_FAIL_MARKERS, PENDING_MARKERS

_IDENTITY_FIELD_SPECS = {
    "lark_open_id": (("openid", "unionid", "userid"), True),
    "lark_name": (("name", "username", "nick", "ennname", "displayname"), False),
    "tenant_key": (("tenantkey", "tenant"), True),
}


def loads(s: str) -> Any:
    return loads_json(s)


def parse_device_login(stdout: str) -> Dict[str, Optional[str]]:
    """``auth login --no-wait --json`` → {device_code, user_code, verification_url, verification_url_complete}."""
    out: Dict[str, Optional[str]] = {
        "device_code": None,
        "user_code": None,
        "verification_url": None,
        "verification_url_complete": None,
    }
    data = loads(stdout)
    if not isinstance(data, dict):
        return out
    for key in ("data", "result", "device", "deviceAuth"):
        inner = data.get(key)
        if isinstance(inner, dict):
            data = {**data, **inner}

    def _g(*names: str) -> Optional[str]:
        for n in names:
            for k, v in data.items():
                if k.lower().replace("_", "") == n and isinstance(v, (str, int)):
                    return str(v)
        return None

    out["device_code"] = _g("devicecode")
    out["user_code"] = _g("usercode")
    out["verification_url"] = _g("verificationurl", "verificationuri")
    out["verification_url_complete"] = _g("verificationurlcomplete", "verificationuricomplete")
    return out


def parse_lark_identity(stdout: str) -> Dict[str, Optional[str]]:
    """``auth status``/``auth list`` output → {lark_open_id, lark_name, tenant_key}."""
    return extract_nested_fields(loads(stdout), _IDENTITY_FIELD_SPECS, strip_underscores=True)


def parse_user_identity_state(stdout: str) -> Optional[bool]:
    """``auth status`` → whether the user identity is usable right now (None if unrecognized)."""
    data = loads(stdout)
    if not isinstance(data, dict):
        return None
    identities = data.get("identities")
    if not isinstance(identities, dict):
        return None
    user = identities.get("user")
    if not isinstance(user, dict):
        return None
    available = user.get("available")
    if isinstance(available, bool):
        return available
    status = str(user.get("status") or "").strip().lower()
    if not status:
        return None
    return status in ("ready", "ok", "active", "valid")


def is_authenticated(stdout: str) -> bool:
    """``auth status`` → whether the user is logged in."""
    state = parse_user_identity_state(stdout)
    if state is not None:
        return state
    data = loads(stdout)
    if isinstance(data, dict):
        for k, v in data.items():
            lk = k.lower().replace("_", "")
            if lk in ("authenticated", "loggedin", "isloggedin", "valid") and v is True:
                return True
    ident = parse_lark_identity(stdout)
    return bool(ident.get("lark_open_id") or ident.get("lark_name"))


def classify_login_result(stdout: str, stderr: str, rc: int) -> str:
    """Classify the result of ``auth login --device-code`` → ``ok`` / ``pending`` / ``error``."""
    blob = ((stdout or "") + "\n" + (stderr or "")).lower()
    if rc == 0 and is_authenticated(stdout):
        return "ok"
    if any(m in blob for m in PENDING_MARKERS):
        return "pending"
    if any(m in blob for m in AUTH_FAIL_MARKERS):
        return "error"
    return "ok" if rc == 0 else "pending"

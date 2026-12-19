"""DingTalk CLI response parsing and QR presentation."""

import re
from typing import Dict, Optional, Tuple

from integrations.cli_connection.parsing import (
    extract_nested_fields,
    loads_json,
    make_qr_data_uri as _make_qr_data_uri,
)

_URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+")
_CODE_RES = (
    re.compile(r'user[_]?code["\s:=]+([A-Za-z0-9][A-Za-z0-9-]{3,15})', re.I),
    re.compile(r'(?:验证码|授权码|码)[：:\s]+([A-Za-z0-9][A-Za-z0-9-]{3,15})'),
)
_SELF_FIELD_SPECS = {
    "dingtalk_user_id": (("userid", "user_id", "unionid"), True),
    "dingtalk_name": (("orgusername", "name", "nick", "username"), False),
    "corp_id": (("corpid", "corp_id"), True),
}


def make_qr_data_uri(url: Optional[str]) -> Optional[str]:
    return _make_qr_data_uri(url, log_tag="dingtalk")


def parse_device_login_output(
    text: str,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Extract (verification URL, user_code, complete URL) from ``dws auth login --device``."""
    if not text:
        return None, None, None
    urls = [u.rstrip(".,;") for u in _URL_RE.findall(text)]
    url = urls[0] if urls else None
    code: Optional[str] = None
    for rx in _CODE_RES:
        m = rx.search(text)
        if m:
            code = m.group(1)
            break
    complete: Optional[str] = None
    if code:
        for u in urls:
            if code in u or "user_code=" in u or "userCode=" in u:
                complete = u
                break
    if complete is None and len(urls) >= 2:
        complete = urls[1]
    return url, code, complete


def parse_auth_status(stdout: str) -> bool:
    """``dws auth status -f json`` → whether authenticated."""
    data = loads_json(stdout)
    return isinstance(data, dict) and bool(data.get("authenticated"))


def parse_get_self(stdout: str) -> Dict[str, Optional[str]]:
    """``dws contact user get-self -f json`` → {dingtalk_user_id, dingtalk_name, corp_id}."""
    return extract_nested_fields(loads_json(stdout), _SELF_FIELD_SPECS)

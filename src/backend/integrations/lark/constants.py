"""Shared Lark (Feishu) integration constants: lark-cli invocation, login markers, messages.

Owner module for ``integrations/lark``. Imports only the standard library; running
login/init tasks stay in ``state``.
"""

from __future__ import annotations

from typing import Any, Dict

# ── 取值词表 ────────────────────────────────────────────────────────

# lark-cli executable name (process, configuration).
LARK_BIN = "lark-cli"
# Arguments for a non-blocking device-code login (service).
DEFAULT_LOGIN_ARGS = ["auth", "login", "--recommend", "--no-wait", "--json"]
# Connection fields cleared when a login finishes or is abandoned (login, service).
CLEAR_LOGIN: Dict[str, Any] = {
    "login_verification_url": None,
    "login_verification_url_complete": None,
    "login_user_code": None,
    "login_device_code": None,
}
# User-facing errors: expired login (service) and missing Lark app (configuration).
EXPIRED_ERROR = "飞书登录已失效（令牌被刷新或过期），请到设置页重新扫码连接飞书"
NO_APP_ERROR = "飞书应用尚未配置，请联系管理员在「插件 → 飞书工作台」初始化飞书应用"
# lark-cli output fragments meaning the login failed for good / is still pending (login, parsing).
AUTH_FAIL_MARKERS = (
    "expired_token", "access_denied", "invalid_grant", "invalid_device_code",
    "authorization_expired", "expired", "denied",
)
PENDING_MARKERS = ("authorization_pending", "pending", "slow_down")


# ── 路径与文件名 ─────────────────────────────────────────────────────

# lark-cli app config file and credential store, relative to a HOME (configuration).
APP_CFG_SUB = ".lark-cli/config.json"
APP_STORE_SUB = ".local/share/lark-cli"

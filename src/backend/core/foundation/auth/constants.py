"""Shared auth constants: permission ladders, capability keys, CE bootstrap account.

Owner module for ``core/foundation/auth``. Imports only the standard library. Capability
keys and permission values are persisted in user/role/team records and read by
the frontend by name: move them, never rename their values.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Literal


# ── 取值词表 ────────────────────────────────────────────────────────

# File/project/KB permission ladder; personal_permissions_iface, edition_ee/auth/* and
# features/knowledge/personal_permissions import it (seam modules keep their own type names).
PermissionLevel = Literal["none", "view", "edit", "admin"]
# Order of PermissionLevel values (admin > edit > view > none) for has_permission-style checks.
PERMISSION_RANK: Dict[str, int] = {"none": 0, "view": 1, "edit": 2, "admin": 3}
# Chat share access ladder; personal_permissions_iface (CE) and edition_ee/auth/chat_share_permissions.
ChatAccessLevel = Literal["none", "read", "edit", "admin"]

# Self-add vs market-install bit for each capability kind (capabilities, me_capabilities, plugin/market installs). Authoring your own needs the
# first; installing from that kind's marketplace needs the second; managing something you
# already have (remove, re-icon, accept an upgrade) is allowed with either.
OWN_FLAG: Dict[str, str] = {
    "skill": "can_add_skill",
    "mcp": "can_add_mcp",
    "plugin": "can_import_plugin",
    "agent": "can_add_agent",
}

MARKET_INSTALL_FLAG: Dict[str, str] = {
    "skill": "can_install_market_skill",
    "mcp": "can_install_market_mcp",
    "plugin": "can_install_market_plugin",
    "agent": "can_install_market_agent",
}

# Boolean capability flags → system defaults (core/foundation/auth/capabilities, edition_ee role/team/user config). Feature permissions and admin-console
# access permissions share the same layered resolution rules.
BOOL_CAPABILITY_DEFAULTS: Dict[str, bool] = {
    "lab_enabled": True,
    # Sites module (list, manage, publish). Split from lab_enabled; migration sitesperm01 copied existing lab values.
    "sites_enabled": True,
    "can_use_api_key": False,
    # Skills, MCPs, plugins and sub-agents: authoring your own (upload / write / import /
    # submit to the market) is separate from installing what the market offers.
    # Migrations mktperm01 (skill, MCP) and mktperm02 (plugin, agent) copied the old single
    # bit into the install bits so nobody gained or lost access on upgrade.
    "can_add_skill": False,
    "can_install_market_skill": False,
    "can_add_mcp": False,
    "can_install_market_mcp": False,
    "can_import_plugin": False,
    "can_install_market_plugin": False,
    "can_add_agent": False,
    "can_install_market_agent": False,
    "can_create_private_kb": False,
    "can_create_public_kb": False,
    "can_create_channel_bot": False,
    "can_switch_model": False,
    "can_use_voice": False,  # Dictation is opt-in, including for administrators.
    # 会话评价：评价卡片（采纳 / 需修改 / 不满意）、「温馨提醒」浮窗与历史对话待评价标记。
    "can_use_evaluation": False,
    # 记忆管理：长期记忆（读取与写入）。关闭后入口隐藏，长期记忆停用，已有记忆保留。
    # Split from can_use_evolution; migration memperm01 copied every existing setting.
    "can_use_memory": True,
    # 进化控制台：进化配置与「待我批准的能力」。关闭后这些一并停用。
    # On by default so upgrading changes nobody's evolution; migration evoperm01 grants it to roles.
    "can_use_evolution": True,
    "can_run_autonomous_loop": True,  # long-running autonomous loop (open in CE, enabled by default, can be disabled per user/team)
    # 自定义对话模式：授予后「设置 → 模式选择」出现，可自建仅本人可见的模式
    "can_manage_chat_modes": False,
    # 智能路由：模式菜单出现「智能路由」，每轮先识别意图再选模式。还要系统配置
    # ``intent_router.enable`` 打开才生效；服务端每轮都重新校验这一位。
    "can_use_intent_router": False,
    # 模式切换：关闭后输入框的模式菜单锁定，服务端每轮把请求的模式换成 ``default_chat_mode``。
    # On by default so upgrading changes nobody's composer; migration modeperm01 grants it to roles.
    "can_switch_chat_mode": True,
    # EE account policy for Personal Agent; CE admits existing users when enabled.
    "can_use_personal_agent": False,
    "can_system_config": False,
    # Security management plugin (security-manager): authorization flag for the agent side
    # to run read-only queries over global audit/invocation logs.
    # The internal_security routes check this; super_admin implicitly enables it.
    "can_security_view": False,
}

# Storage limits in MB: per-file upload caps and total quotas, for My Space and private KBs.
# Stored next to the boolean bits but numeric: a positive integer is a limit, ``0`` is an
# explicit "no limit" (lets a person or a team override a limit set lower in the chain),
# and an absent key means "not configured". The resolved value is ``None`` (no limit) or
# a positive integer.
FILE_LIMIT_KEYS: tuple[str, ...] = ("my_space_upload_limit_mb", "personal_kb_upload_limit_mb")
# Total storage quota keys (MB), same storage rules as FILE_LIMIT_KEYS.
QUOTA_KEYS: tuple[str, ...] = ("my_space_quota_mb", "personal_kb_quota_mb")
# Every numeric limit key; capabilities and the edition_ee config routes iterate it.
UPLOAD_LIMIT_KEYS: tuple[str, ...] = (*FILE_LIMIT_KEYS, *QUOTA_KEYS)

# Default chat mode: the slug a user starts in, and the only mode they get without
# ``can_switch_chat_mode``. Set per person, role or team like the caps above: the first
# layer that sets it wins (personal → role → team); unset everywhere → ``None`` (标准模式).
# Several roles or teams with different values: the most capable wins, in
# ``DEFAULT_MODE_PRECEDENCE`` order, then the slug's alphabetical order.
DEFAULT_CHAT_MODE_KEY: str = "default_chat_mode"

# "Force-all" sentinel for personal ``allowed_apps``: the person is explicitly set to
# see all apps, **overriding** team/role app-whitelist restrictions (symmetric with the
# boolean flags' "personal force-on"). Used only in personal metadata; team/role layers
# don't use it (their "unrestricted" = no allowed_apps key stored). During resolution →
# final allowed_apps = None (= all).
ALL_APPS: str = "*"

# Page-level admin permission flags (also members of BOOL_CAPABILITY_DEFAULTS, using the
# same three-tier resolution).
# The only difference from feature-module flags: ``super_admin`` implies them.
PAGE_ADMIN_FLAGS: tuple[str, ...] = ("can_system_config",)

# Capabilities of an installed module (core/foundation/auth/capabilities): the account sees one only while its
# module runs and the rule the module registered (core/foundation/harness/registry) admits the user.
MODULE_CAPABILITY_FLAGS: tuple[str, ...] = ("can_use_personal_agent",)

# Marker key on a default layer meaning "this layer is authoritative": when present
# (truthy), resolution uses that layer alone — every boolean flag the layer does not
# grant resolves to ``False``, and personal explicit values, lower layers and system
# defaults are all ignored. ``allowed_apps`` comes from the layer too (absent = all).
# Enterprise sets it on the role layer of users configured "by role".
AUTHORITATIVE_LAYER_KEY: str = "__authoritative__"

# CE bootstrap account created by core/foundation/auth/accounts/local_user_bootstrap (first-run login, then forced change).
CE_DEFAULT_ADMIN_USERNAME = "admin"
CE_DEFAULT_ADMIN_PASSWORD = "admin"
# Onboarding version stored on CE users; raising it sends existing users through onboarding again.
CE_ONBOARDING_VERSION = 1
# Capabilities granted to the CE bootstrap admin (local_user_bootstrap, features/desktop/auth/bridge).
CE_DEFAULT_ADMIN_CAPABILITIES: Dict[str, Any] = {
    "role": "super_admin",
    "ce_default_admin": True,
    "lab_enabled": True,
    "sites_enabled": True,
    "can_use_api_key": True,
    "can_add_skill": True,
    "can_install_market_skill": True,
    "can_add_mcp": True,
    "can_install_market_mcp": True,
    "can_import_plugin": True,
    "can_install_market_plugin": True,
    "can_add_agent": True,
    "can_install_market_agent": True,
    "can_create_private_kb": True,
    "can_create_public_kb": False,
    "can_create_channel_bot": True,
    "can_switch_model": True,
    "can_run_autonomous_loop": True,
    "can_manage_chat_modes": False,
    "can_system_config": True,
    "allowed_apps": "*",
}

# extra_data key holding admin-edited profile overrides (core/foundation/auth/accounts/user_profile, local_users).
ADMIN_PROFILE_KEY = "admin_profile"

# API key expiry options (days) for personal, agent and project keys; None means never expires.
# Mirrored by the frontend dropdown (components/common/apiKeyExpiry.ts).
API_KEY_ALLOWED_EXPIRY_DAYS = {7, 30, 90, 180, 365}


# ── 限制与超时 ───────────────────────────────────────────────────────

# Upper bound of a stored MB limit (capabilities, edition_ee config routes): 1 TB; rejects typos rather than limiting anything real.
MAX_UPLOAD_LIMIT_MB = 1024 * 1024


# ── 正则 ──────────────────────────────────────────────────────────

# Local account username / email validation (core/foundation/auth/accounts/local_users).
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{2,32}$")
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

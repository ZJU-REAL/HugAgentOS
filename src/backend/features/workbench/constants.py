"""Constants shared across the workbench feature (plugins, UI contract, external links)."""

from __future__ import annotations

import re

# ── Vocabularies ────────────────────────────────────────────────────────────

# Used by api/plugin_ui.py, api/workbench_workspace.py.
# Static assets shipped inside a plugin package run in a null-origin iframe and
# must never be able to reach back out on their own: everything they need comes
# through the postMessage bridge.
MODULE_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'none'; "
    "form-action 'none'; "
    "base-uri 'none'; "
    "frame-ancestors *"
)

# Built-in workbench applications: id -> (label, kind, route).
# Used by catalog.py, migration_compat.py, migration_plan.py.
BUILTINS = {
    "chat": ("对话", "builtin", "chat"),
    "projects": ("项目", "builtin", "projects"),
    "my_space": ("我的空间", "builtin", "my_space"),
    "ability_center": ("能力中心", "builtin", "ability_center"),
    "app_center": ("应用中心", "builtin", "app_center"),
    "automation": ("定时任务", "builtin", "automation"),
    "sites": ("站点", "builtin", "sites"),
    "lab": ("实验室", "builtin", "lab"),
    "settings": ("设置", "builtin", "settings"),
    "docs": ("帮助", "builtin", "docs"),
    "plan_mode": ("计划模式", "command", "enter_plan"),
}

# ContentBlock id prefix of external-link records (persisted).
# Used by external.py, migration.py, migration_compat.py +1 more.
EXTERNAL_PREFIX = "workbench_external:"

# ContentBlock id prefix of workbench audit records (persisted).
# Used by api/workbench.py, external.py, external_auth.py +2 more.
AUDIT_PREFIX = "workbench_audit:"

# ContentBlock id of the workbench migration receipt (persisted).
# Used by migration.py, migration_compat.py, migration_snapshot.py.
RECEIPT = "workbench_migration:v1"

# Host capabilities a workspace plugin may declare. Used by plugin_catalog.py, plugin_upgrades.py.
WORKSPACE_CAPABILITIES = {
    "background",
    "resource.attach",
    "resource.close",
    "data.query",
    "file.pick",
    "host.info",
    "platform.runtimeCapabilities",
    "badge.update",
    "state.save",
    "resource.command",
    "platform.openExternal",
    "applications",
    "state.load",
    "resource.open",
    "navigation.open",
    "file.save",
    "chat.compose",
    "notification.show",
    "workspace.navigate",
    "resource.lease",
    "workspace",
    "lifecycle.setDirty",
}

# Key prefix of plugin revision leases (persisted).
# Used by plugin_candidate_storage.py, plugin_revisions.py, revocation.py.
PLUGIN_LEASE_PREFIX = "workbench_plugin_lease:"

# ContentBlock id prefix of plugin upgrade records (persisted).
# Used by local_plugin_upgrades.py, plugin_candidate_storage.py, plugin_revisions.py +1 more.
PLUGIN_UPGRADE_PREFIX = "workbench_plugin_upgrade:"

# ContentBlock id prefix of plugin revision history (persisted).
# Used by plugin_candidate_storage.py, plugin_revisions.py, plugin_upgrades.py.
PLUGIN_REVISION_PREFIX = "workbench_plugin_revision:"

# Key prefixes swept when external access is revoked (persisted).
# Used by revocation.py, revocation_sweep.py.
EXTERNAL_PREFIXES = ("workbench_external_ticket:", "workbench_external_challenge:", "workbench_external_intent:",)

# Plugin UI view kinds, group A (document-shaped); read through VIEW_KINDS.
# Grouped exactly like src/frontend/src/plugin-ui/views/: A = document-shaped,
# B = analytical, C = container / interactive. Keep this list in sync with the
# frontend registry — an unknown kind is dropped at install time so a typo shows
# up in the import report instead of as a blank card at runtime.
VIEW_KINDS_DOCUMENT = ("badge", "kv", "list", "table", "markdown", "sections", "metrics")

# Plugin UI view kinds, group B (analytical); read through VIEW_KINDS.
VIEW_KINDS_ANALYTIC = ("timeseries", "ranking", "comparison", "distribution", "score", "timeline")

# Plugin UI view kinds, group C (container / interactive); read through VIEW_KINDS.
VIEW_KINDS_CONTAINER = ("tree-graph", "gallery", "status-list", "trace", "link-card", "tabs")

# All plugin UI view kinds. Used by ui/declarations.py, ui/primitives.py.
VIEW_KINDS = VIEW_KINDS_DOCUMENT + VIEW_KINDS_ANALYTIC + VIEW_KINDS_CONTAINER

# Used by ui/declarations.py.
# L2 module mount points. Each reuses a container the product already has, so a
# module never invents new navigation. Grow this tuple only together with an
# actual host mount — an accepted-but-unrendered surface is a silent no-op.
MODULE_SURFACES = ("canvas", "tool_view")

# Used by ui/declarations.py.
# Bridge methods a module may call. ``grants`` in the manifest narrows this
# further per module; anything outside the list is refused by the host bridge.
# (Theme and locale are not grants: the bridge delivers them unconditionally.)
BRIDGE_METHODS = (
    "data.query",
    "canvas.open",
    "canvas.new_tab",
    "chat.send",
    "clipboard.write",
    "file.save",
    "host.info",
    "resource.attach",
    "resource.command",
)

# ── Limits and timeouts ─────────────────────────────────────────────────────

# How long an application badge stays (s); no other activity record without a revocation of its own
# lasts longer. Used by activity.py, revocation_sweep.py.
BADGE_TTL_S = 3600

# Maximum grants per plugin UI module. Used by ui/declarations.py.
MAX_MODULE_GRANTS = 32

# ── Patterns ────────────────────────────────────────────────────────────────

# Plugin UI contribution id. Used by ui/declarations.py, ui/primitives.py.
UI_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# Tool name referenced by a plugin UI contribution. Used by ui/declarations.py, ui/primitives.py.
UI_TOOL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")

# Used by ui/declarations.py.
# In-process data provider reference: ``package.module:name``. Only functions a
# host-shipped ``extensions.mcp_servers.*`` module deliberately publishes in its
# ``DATA_PROVIDERS`` dict are callable — a manifest cannot name arbitrary code.
UI_PROVIDER_RE = re.compile(r"^extensions\.mcp_servers\.[A-Za-z0-9_.]{1,120}:[A-Za-z_][A-Za-z0-9_]{0,63}$")

"""Shared project constants.

Owner module for ``core/workspace/projects``. Imports only the standard library.
"""

from __future__ import annotations

# ── 取值词表 ────────────────────────────────────────────────────────

# Capability id lists a project environment may pin (environment/config, dependencies, service,
# environment_resources, core/agent/runtime/project_environment). Also the JSON keys stored on projects.
ENVIRONMENT_FIELDS = ("agent_ids", "plugin_ids", "skill_ids", "mcp_ids")

# Fields of a project PATCH by the level that may change them
# (base, edition_ee/services/project_updates).
ADMIN_FIELDS = frozenset({"name", "pinned", "icon_color"})
EDIT_FIELDS = frozenset({"description", "instructions", "memory_enabled", "memory_write_enabled"})

# ── 限制与超时 ───────────────────────────────────────────────────────

# Characters in a project's name (base, project_names); the column holds no more.
MAX_PROJECT_NAME = 120

# ── 路径与文件名 ─────────────────────────────────────────────────────

# The file at a project's root that holds its instructions (instructions, source).
AGENTS_FILENAME = "AGENTS.md"

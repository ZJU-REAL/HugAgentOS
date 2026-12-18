"""Shared project constants.

Owner module for ``core/projects``. Imports only the standard library.
"""

from __future__ import annotations

# ── 取值词表 ────────────────────────────────────────────────────────

# Capability id lists a project environment may pin (environment/config, dependencies, service,
# environment_resources, core/llm/runtime/project_environment). Also the JSON keys stored on projects.
ENVIRONMENT_FIELDS = ("agent_ids", "plugin_ids", "skill_ids", "mcp_ids")

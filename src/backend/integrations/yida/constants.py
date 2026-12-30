"""Shared Yida integration constants.

Owner module for ``integrations/yida``. Imports only the standard library.
"""

from __future__ import annotations

# ── 路径与文件名 ─────────────────────────────────────────────────────

# Sandbox mount point of the Yida workspace (openyida projectRoot; login state persists there).
# Used by storage, mounts, execution, cube_credentials and skill_content.
YIDA_WORKSPACE_MOUNT = "/home/ubuntu/yida-workspace"

YIDA_AUTH_SUBDIR = ".openyida-auth"
YIDA_AUTH_MOUNT = f"{YIDA_WORKSPACE_MOUNT}/{YIDA_AUTH_SUBDIR}"

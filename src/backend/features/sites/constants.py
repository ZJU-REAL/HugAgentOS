"""Constants shared across the published-sites feature."""

from __future__ import annotations


# ── Vocabularies ────────────────────────────────────────────────────────────

# Cookie carrying site password access (client contract). Used by api/sites_serve.py, password.py.
ACCESS_COOKIE_NAME = "jx_site_access"

# Error shown when the account may not use sites. Used by api/internal_sites.py, permission.py.
DENIED_MESSAGE = "站点功能未对当前账号开放"


# ── Limits and timeouts ─────────────────────────────────────────────────────

# Upload cap of a desktop-published site archive. Used by desktop_publish.py, extension.py.
MAX_ARCHIVE_BYTES = 40 * 1024 * 1024

# Maximum site password length. Used by api/sites.py, password.py.
MAX_PASSWORD_LENGTH = 128

# Used by packaging.py, service.py.
# ── Quotas ───────────────────────────────────────────────────────
MAX_SITE_TOTAL_BYTES = 30 * 1024 * 1024  # 30MB / site

# Size cap of one site file. Used by packaging.py, service.py.
MAX_SITE_FILE_BYTES = 10 * 1024 * 1024  # 10MB / file


# ── Paths and file names ────────────────────────────────────────────────────

# Paths left out of a site source snapshot. Used by api/internal_sites.py, packaging.py.
SITE_SOURCE_EXCLUDES = (".git", "node_modules", "__pycache__", ".hugagent-source-manifest.json")

# Build output left out of a site source snapshot. Used by api/internal_sites.py.
BUILD_SOURCE_EXCLUDES = ("dist", ".vite", "*.log")

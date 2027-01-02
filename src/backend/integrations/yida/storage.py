"""Per-user integration credential storage paths."""

from pathlib import Path

from core.foundation.config.settings import settings
from integrations.cli_connection.storage import cli_cache_dir


def yida_cache_dir(user_id: str) -> Path:
    """Backend-local openyida (Yida CLI) login-state persistence directory (one per user)."""
    return cli_cache_dir("yida_cache", user_id)


def yida_workspace_dir(user_id: str) -> Path:
    """Backend absolute path of this user's fixed Yida working directory."""
    return yida_cache_dir(user_id) / "workspace"


def yida_shared_workspace_dir() -> Path:
    """Yida working directory for the script-runner shared sandbox (one per deployment)."""
    return settings.storage.root / "yida_cache" / "__shared__" / "workspace"

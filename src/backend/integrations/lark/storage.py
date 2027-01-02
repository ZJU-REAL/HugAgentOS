"""Per-user integration credential storage paths."""

from pathlib import Path

from core.foundation.config.settings import settings
from integrations.cli_connection.storage import cli_cache_dir, cli_home_dir


def lark_cache_dir(user_id: str) -> Path:
    """Backend-local lark-cli (Feishu/Lark CLI) credential persistence directory (one per user)."""
    return cli_cache_dir("lark_cache", user_id)


def lark_home_dir(user_id: str) -> Path:
    """Per-user ``$HOME`` for lark-cli login (backend subprocesses + opensandbox bind sources)."""
    return cli_home_dir(lark_cache_dir(user_id))


def lark_app_home_dir() -> Path:
    """Org-wide shared Feishu app config HOME (admin one-click init lands here)."""
    return settings.storage.root / "lark_cache" / "__app__" / "home"

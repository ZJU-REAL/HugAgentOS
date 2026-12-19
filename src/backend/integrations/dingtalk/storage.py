"""Per-user integration credential storage paths."""

from pathlib import Path

from integrations.cli_connection.storage import cli_cache_dir, cli_home_dir


def dws_cache_dir(user_id: str) -> Path:
    """Backend-local dws (DingTalk CLI) credential persistence directory (one per user)."""
    return cli_cache_dir("dws_cache", user_id)


def dws_home_dir(user_id: str) -> Path:
    """Per-user ``$HOME`` for dws login (backend subprocesses + opensandbox bind sources)."""
    return cli_home_dir(dws_cache_dir(user_id))

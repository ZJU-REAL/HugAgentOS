"""Per-user integration credential storage paths."""

from pathlib import Path

from integrations.cli_connection.storage import cli_cache_dir, cli_home_dir


def email_cache_dir(user_id: str) -> Path:
    """Backend-local email (himalaya CLI) credential persistence directory (one per user)."""
    return cli_cache_dir("email_cache", user_id)


def email_home_dir(user_id: str) -> Path:
    """Per-user ``$HOME`` for himalaya login (backend verification + opensandbox bind sources)."""
    return cli_home_dir(email_cache_dir(user_id))


def email_himalaya_config(user_id: str) -> Path:
    """Backend absolute path of this user's himalaya ``config.toml`` (under email_home_dir)."""
    return email_home_dir(user_id) / ".config" / "himalaya" / "config.toml"

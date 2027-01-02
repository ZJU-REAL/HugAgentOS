"""Resource credentials use a deployment key or an owner-private local key."""

import base64
import hashlib
import os
import secrets
from pathlib import Path

from core.foundation.config import local_mode
from core.foundation.config.data_dir import local_data_dir
from core.foundation.infra.host_os.file_lock import locked
from cryptography.fernet import Fernet, InvalidToken


def _local_key():
    """This installation's key, created once; concurrent first uses agree on one value."""
    path = Path(local_data_dir()) / ".plugin-resource-key"
    if path.is_symlink():
        raise ValueError("resource_key_symlink_not_allowed")
    secret = path.read_text().strip() if path.is_file() else ""
    if secret:
        return secret
    with locked(path.with_name(path.name + ".lock")):
        # An empty file is a creation that never finished: nothing was sealed with it.
        secret = path.read_text().strip() if path.is_file() else ""
        if not secret:
            secret = secrets.token_urlsafe(48)
            staged = path.with_name(path.name + ".tmp")
            staged.unlink(missing_ok=True)
            with os.fdopen(
                os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
            ) as stream:
                stream.write(secret)
            os.replace(staged, path)
    return secret


def cipher():
    secret = next(
        (
            os.getenv(name, "").strip()
            for name in ("PLUGIN_RESOURCE_SECRET_KEY", "EMAIL_SECRET_KEY")
            if os.getenv(name, "").strip()
        ),
        "",
    )
    if not secret:
        if not local_mode.local_mode_enabled():
            raise ValueError("plugin_resource_encryption_key_required")
        secret = _local_key()
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def encrypt_secret(value):
    return cipher().encrypt(value.encode()).decode()


def decrypt_secret(value):
    if not value:
        return None
    try:
        return cipher().decrypt(value.encode()).decode()
    except (InvalidToken, ValueError):
        return None

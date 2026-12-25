"""Application-layer symmetric encryption helper (encrypt sensitive config/credentials before persisting).

Used for the email plugin's authorization code (IMAP/SMTP app password), which must be
encrypted before being written to ``email_connections.secret_enc``. Based on
``cryptography.Fernet`` (AES128-CBC + HMAC, with a version prefix and integrity check);
the key is the SHA256 of ``EMAIL_SECRET_KEY`` (a deployment secret of any length), or of a
fixed dev placeholder with a warning when it is unset. Changing the secret makes old
ciphertext undecryptable, so the user must re-bind — this is expected behavior.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

# Local-dev fallback, used only when EMAIL_SECRET_KEY is not configured.
# Deployments that relied on the retired ADMIN_TOKEN fallback must set EMAIL_SECRET_KEY to that value.
_DEV_FALLBACK = "hugagent-email-dev-secret-please-override"


def _deployment_secret() -> str:
    sec = (os.environ.get("EMAIL_SECRET_KEY") or "").strip()
    if sec:
        return sec
    if not process_state().warned:
        logger.warning(
            "[crypto] 未配置 EMAIL_SECRET_KEY，邮箱授权码加密使用 dev 兜底密钥；"
            "生产请务必配置 EMAIL_SECRET_KEY，否则重装/换机后旧凭据无法解密。"
        )
        process_state().warned = True
    return _DEV_FALLBACK


def _fernet():
    if process_state().fernet_cache is None:
        from cryptography.fernet import Fernet

        key = base64.urlsafe_b64encode(hashlib.sha256(_deployment_secret().encode("utf-8")).digest())
        process_state().fernet_cache = Fernet(key)
    return process_state().fernet_cache


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a sensitive string (an empty one too), returning a storable ciphertext token."""
    return _fernet().encrypt((plaintext or "").encode("utf-8")).decode("ascii")


def decrypt_secret(token: Optional[str]) -> Optional[str]:
    """Decrypt a token produced by ``encrypt_secret``. Returns None if it can't be decrypted (key changed / data corrupted / None)."""
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except Exception as exc:  # noqa: BLE001  (InvalidToken etc. are all downgraded to None)
        logger.warning("[crypto] decrypt_secret failed: %s", type(exc).__name__)
        return None


@dataclass
class CryptoState:
    warned: object = False
    fernet_cache: object = None


_STATE = CryptoState()


def process_state() -> CryptoState:
    return _STATE

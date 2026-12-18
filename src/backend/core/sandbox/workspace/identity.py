"""Execution identities and user-id validation shared by sandbox providers."""

from __future__ import annotations

import re


USER_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def safe_user_id(user_id: str | None) -> str:
    """Return the value unchanged if valid; return an empty string if invalid/empty.
    Uniform replacement for the scattered ``uid if uid and USER_ID_RE.match(uid) else ""`` idiom."""
    return user_id if user_id and USER_ID_RE.match(user_id) else ""

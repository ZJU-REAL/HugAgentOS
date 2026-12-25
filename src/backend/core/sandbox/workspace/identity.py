"""Execution identities and user-id validation shared by sandbox providers."""

from __future__ import annotations

import re

USER_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def safe_user_id(user_id: str | None) -> str:
    """The user id if valid, else an empty string."""
    return user_id if user_id and USER_ID_RE.match(user_id) else ""

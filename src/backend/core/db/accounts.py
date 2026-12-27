"""Which rows of ``users_shadow`` are accounts."""

from __future__ import annotations

from core.db.constants import DELETED_USER_PREFIX
from core.db.models import UserShadow


def is_account():
    """SQL condition on ``UserShadow``: an account, not the stand-in of a deleted one."""
    return ~UserShadow.user_id.startswith(DELETED_USER_PREFIX, autoescape=True)

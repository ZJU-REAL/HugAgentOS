"""What statistics and log reports share: which rows count, and how they are grouped."""

from __future__ import annotations

from datetime import datetime
from typing import Any, List
from zoneinfo import ZoneInfo

from core.foundation.config.constants import DEFAULT_CRON_TIMEZONE
from core.foundation.db.constants import DELETED_USER_PREFIX
from core.foundation.db.models import ChatMessage, UserShadow
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def is_account():
    """SQL condition on ``UserShadow``: an account, not the stand-in of a deleted one."""
    return ~UserShadow.user_id.startswith(DELETED_USER_PREFIX, autoescape=True)


def model_usage_message_filter():
    """SQL condition on ``ChatMessage``: a model call. History snapshots are not additional calls,
    even when they show old usage."""
    return (ChatMessage.role == "assistant") & ChatMessage.usage_is_history.is_(False)


def local_day(db: Session, column):
    """SQL for the calendar day of ``column`` as people see it, in the platform's time zone.

    Connections run in UTC, so ``date(created_at)`` puts everything before 08:00 in Beijing on the
    previous day.
    """
    if db.get_bind().dialect.name == "postgresql":
        return func.date(func.timezone(DEFAULT_CRON_TIMEZONE, column))
    offset = datetime.now(ZoneInfo(DEFAULT_CRON_TIMEZONE)).utcoffset()
    return func.date(column, f"{int(offset.total_seconds() // 60):+d} minutes")


def distinct_values(db: Session, column) -> List[Any]:
    """The non-null values of ``column``, ascending. The column must lead an index.

    ``SELECT DISTINCT`` visits every row; a log table has hundreds of thousands of rows and a few
    dozen tool names. This walks the index instead: the smallest value, then the smallest value
    above it, and so on, one lookup per distinct value.
    """
    walk = select(func.min(column).label("value")).cte("distinct_values", recursive=True)
    following = (
        select(func.min(column)).where(column > walk.c.value).correlate(walk).scalar_subquery()
    )
    walk = walk.union_all(select(following).where(walk.c.value.isnot(None)))
    return list(db.scalars(select(walk.c.value).where(walk.c.value.isnot(None))))

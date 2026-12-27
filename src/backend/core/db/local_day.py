"""Group timestamps by calendar day as people see it.

Connections run in UTC, so ``date(created_at)`` puts everything before 08:00 in Beijing on the
previous day.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from core.config.constants import DEFAULT_CRON_TIMEZONE
from sqlalchemy import func
from sqlalchemy.orm import Session


def local_day(db: Session, column):
    """SQL for the calendar day of ``column`` in the platform's time zone."""
    if db.get_bind().dialect.name == "postgresql":
        return func.date(func.timezone(DEFAULT_CRON_TIMEZONE, column))
    offset = datetime.now(ZoneInfo(DEFAULT_CRON_TIMEZONE)).utcoffset()
    return func.date(column, f"{int(offset.total_seconds() // 60):+d} minutes")

"""Timezone-aware cron scheduling shared by automation and personal-agent schedules."""
from datetime import datetime
from typing import Optional
from croniter import croniter
import pytz


def compute_next_run(
    cron_expression: str,
    timezone: str = "Asia/Shanghai",
    base_time: Optional[datetime] = None,
) -> datetime:
    """The next fire time as an aware UTC datetime; the expression is read in ``timezone``."""
    tz = pytz.timezone(timezone)
    base = base_time or datetime.now(tz)
    if base.tzinfo is None:
        base = tz.localize(base)
    return croniter(cron_expression, base).get_next(datetime).astimezone(pytz.utc)

"""When a proactive check is due. Plain arithmetic on the stored settings and state: no query, no
model call, and the time is always an argument.

A proactive day starts at the owner's morning time. It has a morning and an evening window, each open
for a while after its time, and idle checks between them."""

import hashlib
from datetime import datetime, timedelta

from core.foundation.config.personal_agent_settings import personal_agent_settings
from personal_agent.scheduling.proactive_state import minutes_of_day

_MAX_IDLE_MINUTES = 720
# One default time must not start every check in the same minute: each agent has a fixed offset below this.
_JITTER_SEC = 1800
# A window missed by more than this is dropped, not made up later.
_GRACE_SEC = 7200
# No idle check this close to the evening one.
_IDLE_GAP_SEC = 3600
# Admissions of one window; see settle_proactive.
_MAX_ATTEMPTS = 3
# An admitted check that was never settled is forgotten after this.
_PENDING_MAX_SEC = 1800


def idle_minutes():
    """Minutes without a check and without the user before an idle check. 0 turns idle checks off."""
    return min(_MAX_IDLE_MINUTES, personal_agent_settings().proactive_idle_minutes)


def idle_daily_max():
    return personal_agent_settings().proactive_idle_daily_max


def local(now, timezone):
    from personal_agent.scheduling.schedules import zone

    return datetime.fromtimestamp(now, zone(timezone))


def local_day(timezone, now):
    return local(now, timezone).date().isoformat()


def jitter(agent_id):
    """A fixed offset per agent, so that one default time does not start every check in the same minute."""
    return int(hashlib.sha256(agent_id.encode()).hexdigest()[:8], 16) % _JITTER_SEC


def audit_day(agent_id):
    """The weekday (0 Monday to 4 Friday) whose evening check is the agent's weekly audit."""
    return int(hashlib.sha256(("audit:" + agent_id).encode()).hexdigest()[:8], 16) % 5


def windows(hb, timezone, now, offset):
    """(day, morning, evening): the proactive day that now falls in, and its two times as epochs."""
    start, end = minutes_of_day(hb["active_hours"]["start"]), minutes_of_day(
        hb["active_hours"]["end"]
    )
    moment = local(now - offset, timezone)
    morning = moment.replace(hour=start // 60, minute=start % 60, second=0, microsecond=0)
    if morning > moment:
        morning -= timedelta(days=1)
    evening = morning.replace(hour=end // 60, minute=end % 60)
    if evening <= morning:
        evening += timedelta(days=1)  # an end before the start is on the next day
    return morning.date().isoformat(), morning.timestamp() + offset, evening.timestamp() + offset


def backoff(state):
    """0: all checks. 1: no idle checks. 2: the morning check only. From the summaries the user did not answer."""
    ignored = (state or {}).get("ignored", 0)
    return 2 if ignored >= 6 else 1 if ignored >= 3 else 0


_DAY_KEYS = ("morning", "evening", "idle", "attempts")


def new_day(state, day):
    """The state at the start of a proactive day: the counts start again; what was reviewed, told and ignored carries over."""
    return {
        **{key: value for key, value in state.items() if key not in _DAY_KEYS},
        "day": day,
        "idle": 0,
    }


def next_morning(timezone, morning, offset):
    """The morning time of the next local day. A calendar day, not 24 hours: the day the clocks change
    is an hour longer or shorter."""
    return (local(morning - offset, timezone) + timedelta(days=1)).timestamp() + offset


def due(hb, timezone, now, active, offset, audit=None):
    """(window, next_check, state). window is the check to consider now, or None; next_check is when to
    look again. active is the epoch of the owner's last activity; audit is the weekday whose evening
    check is the weekly audit. No model call and no query here."""
    day, morning, evening = windows(hb, timezone, now, offset)
    state = dict(hb.get("proactive") or {})
    if state.get("day") != day:
        state = new_day(state, day)
    pending = state.get("pending")
    if pending and now - pending["at"] < _PENDING_MAX_SEC:
        return None, now + 60, state  # not ended yet
    state.pop("pending", None)
    attempts = state.get("attempts") or {}
    tomorrow = next_morning(timezone, morning, offset)
    level = backoff(state)
    open_ = lambda window: not state.get(window) and attempts.get(window, 0) < _MAX_ATTEMPTS
    if open_("morning") and now < morning + _GRACE_SEC:
        return "morning", now, state
    if now >= evening:
        if open_("evening") and now < evening + _GRACE_SEC and level < 2:
            weekly = audit is not None and local(evening - offset, timezone).weekday() == audit
            return ("audit" if weekly else "evening"), now, state
        return None, tomorrow, state
    idle = idle_minutes() * 60
    if (
        not idle
        or level >= 1
        or state.get("idle", 0) >= idle_daily_max()
        or attempts.get("idle", 0) >= idle_daily_max() + _MAX_ATTEMPTS
    ):
        return None, evening, state
    ready = max(state.get("last_at") or 0, morning, active or 0) + idle
    if ready > evening - _IDLE_GAP_SEC:
        return None, evening, state
    if ready > now:
        return None, ready, state
    return "idle", now, state

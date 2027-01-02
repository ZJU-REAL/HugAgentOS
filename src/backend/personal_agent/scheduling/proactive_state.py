"""The stored settings and state of an owner's proactive checks: config["heartbeat"].

settings() reads them with their defaults, validate() merges what the owner changes, and every
write goes through locked() and schedules.store(), or mutate(): several writers share the agent's config.
"""

import re
import time

from core.foundation.db.engine import SessionLocal
from personal_agent.constants import PROACTIVE_WEB_ONLY
from personal_agent.models import PersonalAgent
from personal_agent.scheduling.schedules import store
from sqlalchemy import select

_DEFAULT_HOURS = {"start": "08:30", "end": "20:00"}
# "enabled" and "every_minutes" are accepted from older clients and ignored.
_SETTINGS = {"enabled", "every_minutes", "active_hours", "channel_id"}
_IGNORED_SETTINGS = {"enabled", "every_minutes"}


def locked(db, uid):
    """(the agent's row, locked; a copy of its config; its settings())."""
    from personal_agent.identity.config import locked_agent

    agent = locked_agent(db, uid)
    config = dict(agent.config or {})
    return agent, config, settings(config)


def change_in(db, agent_id, change, *, skip_locked=False, default=None):
    """Change the settings and state under the row lock, in the caller's transaction: change(hb) returns
    (whether to write, the result). default is returned when there is no such agent, or, with
    skip_locked, when somebody else holds its row."""
    agent = db.scalar(
        select(PersonalAgent)
        .where(PersonalAgent.id == agent_id)
        .with_for_update(skip_locked=skip_locked, key_share=True)
        .execution_options(populate_existing=True)
    )
    if agent is None:
        return default
    config = dict(agent.config or {})
    hb = settings(config)
    changed, result = change(hb)
    if changed:
        store(agent, {**config, "heartbeat": hb})
    return result


def mutate(agent_id, change, *, skip_locked=False, default=None):
    """change_in() in a session of its own."""
    with SessionLocal() as db:
        result = change_in(db, agent_id, change, skip_locked=skip_locked, default=default)
        db.commit()
        return result


def minutes_of_day(value):
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", value if isinstance(value, str) else "")
    if not match:
        raise ValueError("Use HH:MM for the morning and evening times")
    return int(match.group(1)) * 60 + int(match.group(2))


def _usable_hours(hours):
    try:
        return minutes_of_day(hours["start"]) != minutes_of_day(hours["end"])
    except (ValueError, KeyError, TypeError):
        return False


def settings(config):
    """The settings and state with defaults. There is no switch: every Personal Agent has proactive checks.
    "enabled" and "every_minutes" of the older heartbeat may still be stored; they are not read."""
    stored = dict((config or {}).get("heartbeat") or {})
    hb = {"active_hours": dict(_DEFAULT_HOURS), "channel_id": None, **stored}
    # Equal times meant "all day" to the older heartbeat. A check needs two different times.
    if not _usable_hours(hb["active_hours"]):
        hb["active_hours"] = dict(_DEFAULT_HOURS)
    return hb


def validate(patch, config, now=None, channels=()):
    """Merge a settings patch into config["heartbeat"] and return the new object.
    channels: the bots Hugo answers, which a chosen bot must be one of."""
    now = now or time.time()
    if not isinstance(patch, dict):
        raise ValueError("Proactive settings must be an object")
    if set(patch) - _SETTINGS:
        raise ValueError("Unknown proactive setting")
    patch = {key: value for key, value in patch.items() if key not in _IGNORED_SETTINGS}
    current = settings(config)
    if "active_hours" in patch:
        hours = patch["active_hours"]
        if not isinstance(hours, dict) or set(hours) != {"start", "end"}:
            raise ValueError("Give a morning and an evening time")
        if minutes_of_day(hours["start"]) == minutes_of_day(hours["end"]):
            raise ValueError("The morning and evening times must differ")
    if "channel_id" in patch:
        channel = patch["channel_id"] or None
        if channel not in (None, PROACTIVE_WEB_ONLY) and channel not in channels:
            raise ValueError("The bot is not connected to Personal Agent")
        patch = {**patch, "channel_id": channel}
    merged = {**current, **patch}
    # New times: the scheduler looks again at once instead of at the time it worked out from the old ones.
    if "active_hours" in patch and merged.get("next_run"):
        merged["next_run"] = now
    return merged

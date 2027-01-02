"""Proactive checks: the agent goes through the user's list in the morning, in the evening and when the user is idle.

The list is HEARTBEAT.md in the workspace. A due check becomes one turn of the agent in the main
conversation (see conversation/router/), like a finished task. Before it, the platform looks for
leads in the database (proactive_probe.py). The turn usually ends quiet; items that need tools go
to one background task, whose result comes back as one summary. Settings and state live in
config["heartbeat"]; there is no table of its own. There is no loop of its own either: the scheduler of
scheduling/schedules.py (sweep) finds the agents whose check is due and calls fire_one. The names "heartbeat" and HEARTBEAT.md are the
older names of the same thing.
"""
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone as utc_zone

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from core.foundation.config.personal_agent_settings import personal_agent_settings
from core.foundation.db.models import ChatMessage, ChatRun, ChatSession
from core.foundation.db.repository.chat import ChatMessageRepository
from core.foundation.infra.time import as_utc, utc_now
from personal_agent import access
from personal_agent.models import PersonalAgent, PersonalMessageInbox, PersonalWorkItem
from personal_agent.constants import HEARTBEAT_EVENT, HEARTBEAT_KEY_PREFIX, PROACTIVE_WEB_ONLY, TRIGGER_OPEN_STATUSES
from personal_agent.scheduling.proactive_clock import audit_day, backoff, due, jitter, local, local_day, new_day, windows
from personal_agent.scheduling.proactive_list import checklist_items, ensure_checklist, has_news, read_checklist, sweep_drafts
from personal_agent.scheduling.proactive_state import locked, mutate, settings
from personal_agent.scheduling.proactive_told import told_entries
from personal_agent.scheduling.schedules import store

log = logging.getLogger(__name__)
SKIP_RETRY_SEC = 1800
BUSY_RETRY_SEC = 120
# With the deployment switch off, an agent is looked at again after this.
SWITCH_RETRY_SEC = 3600
# A check whose agent changed between the look and the lock is looked at again in the next sweep.
LOOK_AGAIN_SEC = 15
# How far back the owner's activity is looked for: an idle check asks about the last hours only.
ACTIVE_LOOKBACK_SEC = 43200
SEED_BATCH = 200
# A check that waited this long for its turn is out of date.
STALE_SEC = 600
# Quiet checks leave an event row; it is removed after this time.
KEEP_QUIET_SEC = 86400
MANUAL_INTERVAL_SEC = 60
SKIP_REASONS = {
    "paused": "Personal Agent is paused",
    "no_permission": "Personal Agent is not enabled for this account",
    "busy": "The agent is answering a message; try again in a moment",
    "empty_checklist": "HEARTBEAT.md has no items to check",
    "proactive_running": "The previous proactive check has not ended",
    "daily_limit": "The daily limit of proactive checks is reached",
}
# How a check's own turn can end; a turn outcome closes the admitted check (settle_proactive).
TURN_OUTCOMES = {"quiet", "alert", "delegated", "duplicate", "failed", "stale"}
# Refs the probe named, kept a week for the weekly audit to compare with.
LEADS_KEEP_SEC = 7 * 86400
LEADS_MAX = 200

def server_enabled():
    return personal_agent_settings().heartbeat_enabled

def daily_max():
    """A backstop: no agent is admitted more often than this in one day."""
    return personal_agent_settings().heartbeat_daily_max


def admit_per_cycle():
    """Checks one backend process admits in one sweep of the scheduler (every 15 seconds)."""
    return personal_agent_settings().proactive_admit_per_cycle

def max_waiting():
    """Checks that may wait for the Router at one time, over all agents and all backend processes.
    Each process admits on its own; this is what they share. More than the Router ends within the
    ten minutes a check may wait (STALE_SEC) would only be dropped and tried again."""
    return personal_agent_settings().proactive_max_waiting

def admit_budget(db):
    """How many checks this sweep may admit: its own share, less when checks already wait for the Router."""
    waiting = db.scalar(select(func.count()).select_from(PersonalMessageInbox).where(
        PersonalMessageInbox.kind == HEARTBEAT_EVENT, PersonalMessageInbox.status.in_(TRIGGER_OPEN_STATUSES))) or 0
    return max(0, min(admit_per_cycle(), max_waiting() - waiting))


def is_beat_key(key):
    return (key or "").startswith(HEARTBEAT_KEY_PREFIX)


_unavailable_cache = {}

def unavailable(db, agent):
    """What the list asks for but cannot be done now: "email" (an email item, no connected mailbox),
    "channel" (no direct IM chat to send to: summaries stay on the web)."""
    cached = _unavailable_cache.get(agent.id)
    if cached and time.monotonic() - cached[0] < 30: return list(cached[1])
    from integrations.email.models import EmailConnection
    from personal_agent.channels.channel_bridge import home_origin
    config, missing = agent.config or {}, []
    if re.search(r"邮箱|邮件|e-?mail", checklist_items(read_checklist(agent.id)), re.IGNORECASE):
        row = db.get(EmailConnection, agent.user_id) if config.get("email_enabled") else None
        if not row or row.status != "connected": missing.append("email")
    # "Web only" is the user's choice, not something missing.
    if settings(config)["channel_id"] != PROACTIVE_WEB_ONLY and home_origin(db, agent.chat_id) is None: missing.append("channel")
    if len(_unavailable_cache) > 2000: _unavailable_cache.clear()
    _unavailable_cache[agent.id] = (time.monotonic(), missing)
    return list(missing)

def view(config, db=None, agent=None):
    """Settings, state and the last outcome, for the page. "unavailable" needs db and the agent row."""
    from personal_agent.scheduling.schedules import user_zone, zone
    hb = settings(config)
    tz = zone(user_zone(config))
    stamp = lambda epoch: datetime.fromtimestamp(epoch, tz).isoformat() if epoch else None
    last = hb.get("last") or {}
    state = {key: value for key, value in (hb.get("proactive") or {}).items() if key not in ("leads", "lead_names")}
    return {"active_hours": hb["active_hours"], "channel_id": hb["channel_id"], "next_run": stamp(hb.get("next_run")),
            "last": {**last, "at": stamp(last.get("at"))} if last else None, "stats": hb.get("stats") or {},
            "proactive": {**state, "backoff": backoff(state)},
            "unavailable": unavailable(db, agent) if db is not None and agent is not None else []}


def last_active_at(db, agent, now=None):
    """When the owner last did something in the last hours: wrote to the agent, or started a run in an
    ordinary chat. Runs the agent itself started do not count: its own conversation and task chats are
    reserved chats, and the runs its tasks start in the owner's chats are known by their operations."""
    from personal_agent.scheduling.proactive_probe import agent_runs, own_runs
    now = now or time.time()
    since = datetime.fromtimestamp(now - ACTIVE_LOOKBACK_SEC, utc_zone.utc)
    wrote = db.scalar(select(func.max(PersonalMessageInbox.created_at)).where(PersonalMessageInbox.agent_id == agent.id,
        PersonalMessageInbox.kind == "message", PersonalMessageInbox.created_at >= since))
    ran = db.scalar(select(func.max(ChatRun.created_at)).join(ChatSession, ChatSession.chat_id == ChatRun.chat_id)
        .where(own_runs(agent.user_id, agent_runs(db, agent.user_id, now - ACTIVE_LOOKBACK_SEC)), ChatRun.created_at >= since))
    stamps = [as_utc(stamp).timestamp() for stamp in (wrote, ran) if stamp]
    return max(stamps) if stamps else None

def check(db, agent, hb, now, manual=False):
    """The reason to skip this check, or None. No model call is made here. The time is not judged here: due() does."""
    from personal_agent.scheduling.schedules import user_zone
    timezone = user_zone(agent.config)
    if agent.status != "ready": return "paused"
    if not access.allowed(db, agent.user_id): return "no_permission"
    day = hb.get("day") or {}
    if not manual and day.get("date") == local_day(timezone, now) and day.get("beats", 0) >= daily_max(): return "daily_limit"
    if db.scalar(select(PersonalMessageInbox.message_id).where(PersonalMessageInbox.agent_id == agent.id,
            PersonalMessageInbox.status.in_(TRIGGER_OPEN_STATUSES)).limit(1)): return "busy"
    # The task of the previous check is still at work. One that waits for the user (an approval) does not
    # hold the next check back: it may wait for days, and the wait itself is a lead (proactive_probe).
    if db.scalar(select(PersonalWorkItem.id).where(PersonalWorkItem.agent_id == agent.id,
            PersonalWorkItem.request_key.like(HEARTBEAT_KEY_PREFIX + "%"),
            PersonalWorkItem.status.in_(("queued", "running", "computer_wait"))).limit(1)): return "proactive_running"
    if not checklist_items(read_checklist(agent.id)): return "empty_checklist"
    return None

def admit(db, agent, key, slot, now, manual=False, window=None, found=None):
    """The check's event message and its inbox row. The unique request key admits one check per key."""
    from personal_agent.scheduling.schedules import user_zone
    label = local(now, user_zone(agent.config)).strftime("%Y-%m-%d %H:%M (%A)") + (" " + window if window else "")
    message = ChatMessageRepository(db).create({"message_id": "pa_hb_" + uuid.uuid4().hex, "chat_id": agent.chat_id,
        "role": "system", "content": "[Heartbeat] " + label,
        "extra_data": {"event": HEARTBEAT_EVENT, "slot": slot, "manual": manual, "window": window}}, commit=False)
    from personal_agent.conversation.router.triggers import enqueue
    enqueue(db, agent, kind="heartbeat", message=message, request_key=key,
            payload={"kind": HEARTBEAT_EVENT, "slot": slot, "manual": manual, "window": window, "found": found})
    db.flush()
    return message.message_id

def _count(hb, timezone, now):
    today = local_day(timezone, now)
    day = hb.get("day") or {}
    hb["day"] = {"date": today, "beats": (day.get("beats", 0) if day.get("date") == today else 0) + 1}

def _record_skip(hb, reason, now):
    last = hb.get("last") or {}
    # One write per change of reason: an agent that stays busy does not rewrite it every time.
    if last.get("outcome") != "skipped" or last.get("reason") != reason:
        hb["last"] = {"at": now, "outcome": "skipped", "reason": reason}

def _remember_mail(state, found):
    """Keep the highest uid of the untold mail these leads show. A check has now been asked about
    that mail; only mail after it starts an idle check (proactive_probe.probe)."""
    uids = ((found or {}).get("untold") or {}).get("uids") or []
    # Concatenation, not a starred display: Cython 3.0.12 (commercial build) rejects `[a, *b]` here.
    if uids: state["mail_seen"] = max([state.get("mail_seen") or 0] + list(uids))

def _remember_leads(state, found, now):
    """Keep the refs the probe named for a week: the weekly audit counts what was in neither them nor told."""
    from personal_agent.scheduling.proactive_probe import refs_of
    leads = {ref: at for ref, at in (state.get("leads") or {}).items() if now - at < LEADS_KEEP_SEC}
    leads.update({ref: now for ref in (found["nominated"] if "nominated" in found else refs_of(found))})
    state["leads"] = dict(sorted(leads.items(), key=lambda item: item[1])[-LEADS_MAX:])
    # The titles of this check's leads: a summary that names a title told that matter, tag or no tag.
    state["lead_names"] = {item["ref"]: item["title"] for items in found.values() if isinstance(items, list)
                           for item in items if isinstance(item, dict) and item.get("ref") and item.get("title")}

def _wrote_since(db, agent, sent):
    """Whether the owner wrote to the agent after the summary sent at `sent`."""
    return bool(db.scalar(select(PersonalMessageInbox.message_id).where(PersonalMessageInbox.agent_id == agent.id,
        PersonalMessageInbox.kind == "message", PersonalMessageInbox.created_at > datetime.fromtimestamp(sent, utc_zone.utc)).limit(1)))

def _decide(hb, timezone, now, active, agent_id, wrote=None):
    """(window, next_check, ask): what is due now, with the owner's answer to the last summary taken in.
    No query here. ask is True when the answer is needed and wrote is not given: get _wrote_since and
    call again. Changes hb in place.

    The last summary is judged once, at an admission: answered (the count of unanswered summaries is
    cleared) or not (one more). A later message still clears the count, also at a look that admits
    nothing because the backoff holds the check back: the owner's answer brings it back at once, and
    a summary is not counted as unanswered there."""
    plan = lambda: due(hb, timezone, now, active, jitter(agent_id), audit_day(agent_id))
    window, next_check, hb["proactive"] = plan()
    state = hb["proactive"]
    sent, judged, before = state.get("reported_at"), state.get("judged"), state.get("ignored", 0)
    if not sent or (judged and not before) or not (window or backoff(state)): return window, next_check, False
    if wrote is None: return window, next_check, True
    if wrote:
        state["ignored"] = 0
        if not judged: hb["stats"] = {**(hb.get("stats") or {}), "responded": (hb.get("stats") or {}).get("responded", 0) + 1}
    elif not window: return window, next_check, False
    elif not judged: state["ignored"] = before + 1
    state["judged"] = True
    # An answered summary lifts the backoff, an unanswered one adds to it: both change what is due.
    if state["ignored"] != before: window, next_check, hb["proactive"] = plan()
    return window, next_check, False

def _mark_listed(db, uid):
    agent, config, hb = locked(db, uid)
    hb["proactive"] = {**(hb.get("proactive") or {}), "listed": True}
    store(agent, {**config, "heartbeat": hb})
    db.commit()

def _ensure_listed(db, uid, agent_id, name):
    """Write the default list of an agent that has none yet. Its own sessions: call it without a row lock."""
    try: written = ensure_checklist(agent_id, name, first=True)
    except Exception as exc:  # noqa: BLE001 - a list that cannot be written now is written at the next look
        log.info("Proactive list not written (%s)", type(exc).__name__)
        written = None
    if written is not None: _mark_listed(db, uid)

def _scheduled(hb, now):
    return bool((hb.get("proactive") or {}).get("seeded") and hb.get("next_run") and hb["next_run"] <= now)

def _stamp(window, state):
    """What the look decided on. The lock compares it: an agent that changed in between is looked at again."""
    return (window, state.get("day"), state.get("last_at"), state.get("chats_at"), state.get("ignored", 0))


def _leads(db, agent, hb, window, now, reason):
    """The leads of a check that may run. The mailbox is a network call with the owner's credentials: it
    is read only for a check that passed check() (never for an account without permission or with an
    empty list, and not at every retry of a busy agent), and with no transaction open."""
    from personal_agent.scheduling import proactive_probe
    if reason: return None
    account = proactive_probe.mail_account(db, agent)
    db.rollback()
    # The mail the user already heard of, by uid: the mailbox says which unanswered mail is not among it.
    told = {item["ref"][6:] for item in told_entries(hb, now) if item["ref"].startswith("email:")}
    mail = (proactive_probe.mail_counts(account, (hb.get("proactive") or {}).get("last_at") or now - 86400, now, told)
            if account else (None, None))
    return proactive_probe.probe(db, agent, hb, window, now, mail)

def _look(db, uid, now, hold=None):
    """Everything a due check needs to read, before the agent's row is locked: the owner's activity and
    answer, the reason not to run, the leads. The Router takes the same row lock for every turn of the
    owner; it must not wait for these queries, a file and a mailbox. None when no check is due.
    With hold (the sweep has admitted its share) only the time is decided."""
    from personal_agent.scheduling.schedules import user_zone
    agent = db.scalar(select(PersonalAgent).where(PersonalAgent.user_id == str(uid)).execution_options(populate_existing=True))
    config = dict(agent.config or {}) if agent is not None else {}
    hb = settings(config)
    if agent is None or not _scheduled(hb, now) or not server_enabled():
        db.rollback()
        return None
    agent_id, name, timezone = agent.id, config.get("name"), user_zone(config)
    listed, sent = (hb.get("proactive") or {}).get("listed"), (hb.get("proactive") or {}).get("reported_at")
    active = last_active_at(db, agent, now)
    window, _, ask = _decide(hb, timezone, now, active, agent_id)
    wrote = None
    if ask:
        wrote = _wrote_since(db, agent, sent)
        hb = settings(config)
        window, _, _ = _decide(hb, timezone, now, active, agent_id, wrote)
    look = {"active": active, "sent": sent, "wrote": wrote, "stamp": _stamp(window, hb["proactive"]),
            "reason": None, "found": None, "links": False}
    # No transaction stays open over the file and network calls below.
    db.rollback()
    if not listed: _ensure_listed(db, uid, agent_id, name)
    if window is None or hold is not None: return look
    look["reason"] = check(db, agent, hb, now)
    look["found"] = _leads(db, agent, hb, window, now, look["reason"])
    look["links"] = window == "morning" or has_news(read_checklist(agent_id))
    db.rollback()
    return look

def _mark_ran(db, uid, day, window, now):
    """Mark an already-existing window key as done and advance next_run."""
    agent, config, hb = locked(db, uid)
    state = dict(hb.get("proactive") or {})
    if state.get("day") != day: state = new_day(state, day)
    if window == "idle": state["idle"] = state.get("idle", 0) + 1
    else: state["evening" if window == "audit" else window] = True
    hb["proactive"], hb["next_run"] = state, now + 60
    store(agent, {**config, "heartbeat": hb})
    db.commit()

def fire_one(db, uid, now, hold=None):
    """Consider the check of one owner: admit it, or store why not and when to look again. True when admitted.
    hold is set when this sweep has admitted its share: a check that is due is not admitted and is
    looked at again at that time. Called by the scheduler (schedules.sweep) for every due agent.

    What is read is read before the lock (_look); under the lock only next_run, pending and what the
    look decided on are checked again, and the admission is written."""
    from personal_agent.scheduling.schedules import resync, user_zone
    look = _look(db, uid, now, hold)
    agent, config, hb = locked(db, uid)
    if not _scheduled(hb, now):
        # Nothing is due here. A column that says otherwise is put right, or the row would be read in every sweep.
        resync(db, agent, config)
        return False
    timezone = user_zone(config)

    def save(when, reason=None):
        hb["next_run"] = when
        if reason: _record_skip(hb, reason, now)
        store(agent, {**config, "heartbeat": hb})
        db.commit()

    if not server_enabled():
        # The deployment switch is off: the agent keeps its state and is looked at again later.
        save(now + SWITCH_RETRY_SEC)
        return False
    if look is None or (hb.get("proactive") or {}).get("reported_at") != look["sent"]:
        save(now + LOOK_AGAIN_SEC)
        return False
    window, next_check, ask = _decide(hb, timezone, now, look["active"], agent.id, look["wrote"])
    state = hb["proactive"]
    if window is None:
        # Never at or before now, whatever due() worked out: a time in the past would bring the agent back in every sweep.
        save(max(next_check, now + 60))
        return False
    if ask or _stamp(window, state) != look["stamp"]:
        save(now + LOOK_AGAIN_SEC)
        return False
    if hold is not None:
        save(hold)
        return False
    reason, found = look["reason"], look["found"]
    if reason:
        # A conversation or a task in progress delays the check a little; the window's grace decides whether it still runs.
        save(now + (BUSY_RETRY_SEC if reason in ("busy", "proactive_running") else SKIP_RETRY_SEC), reason)
        return False
    if window == "idle" and not found["changed"]:
        # Nothing new happened: no model call. What only persists waits for the morning or evening check.
        # Look again after one more idle period; this does not count as a check.
        state["last_at"] = now
        hb["stats"] = {**(hb.get("stats") or {}), "probe_skipped": (hb.get("stats") or {}).get("probe_skipped", 0) + 1}
        # The next time is worked out again from here: one more idle period, or the evening check when
        # that comes first (now + the idle period alone would run past it).
        later = due(hb, timezone, now, look["active"], jitter(agent.id), audit_day(agent.id))[1]
        save(max(later, now + 60))
        return False
    # The weekly audit takes the place of that day's evening check.
    slot = "evening" if window == "audit" else window
    attempts = state.get("attempts") or {}
    attempt = attempts.get(slot, 0) + 1
    count = state.get("idle", 0) + 1 if window == "idle" else 0
    # The same day, window and attempt build the same key on every worker: one admission each.
    key = HEARTBEAT_KEY_PREFIX + ":".join([state["day"], window, str(count), str(attempt)])
    try:
        admit(db, agent, key, int(now), now, window=window, found=found)
    except IntegrityError:
        db.rollback()
        _mark_ran(db, uid, state["day"], window, now)
        return False
    # The window is marked only when its turn ends (settle_proactive): a check that is dropped or fails is tried again.
    state["pending"] = {"window": window, "attempt": attempt, "at": now}
    state["attempts"] = {**attempts, slot: attempt}
    _remember_leads(state, found, now)
    _remember_mail(state, found)
    state["links"] = look["links"]
    # Only the summary of the audit itself is compared with the week's leads (remember_told).
    if window == "audit": state["audit_at"] = now
    else: state.pop("audit_at", None)
    _count(hb, timezone, now)
    save(now + 60)
    return True

def fire_due(db, now=None):
    """Run one sweep of the scheduler; the number of proactive checks admitted. There is no loop for
    proactive checks alone: the due agents are found by schedules.sweep, through the index on next_due_at."""
    from personal_agent.scheduling.schedules import sweep
    return sweep(db, now)[1]

def is_seeded(config):
    return bool((((config or {}).get("heartbeat") or {}).get("proactive") or {}).get("seeded"))

def seed_one(db, uid, now=None):
    """Schedule an agent for proactive checks: set next_run and mark the windows already past as done.
    True when seeded. New and old agents take the same path; an older "enabled: false" does not count,
    the switch is gone. The default list is written when the agent is first looked at (_look)."""
    from personal_agent.scheduling.schedules import user_zone
    now = now or time.time()
    agent, config, hb = locked(db, uid)
    state = dict(hb.get("proactive") or {})
    if state.get("seeded") or agent.status != "ready" or not access.allowed(db, agent.user_id):
        db.rollback()
        return False
    day, _, evening = windows(hb, user_zone(config), now, jitter(agent.id))
    # No check right at the start: the windows already past count as done. The first check is the next window.
    hb["proactive"] = {**state, "day": day, "idle": 0, "morning": True, "evening": now >= evening, "last_at": now, "seeded": True}
    # Straight to the time of the next look: agents seeded together at a start are not all due at once,
    # in front of other agents' schedules.
    window, next_check, _ = due(hb, user_zone(config), now, None, jitter(agent.id), audit_day(agent.id))
    hb["next_run"] = now if window else next_check
    store(agent, {**config, "heartbeat": hb})
    db.commit()
    return True

def seed_if_new(db, agent):
    """Seed the agent when it was never scheduled. For the moments an agent becomes usable: it is created,
    or its owner comes back to one that could not be seeded before (paused, no permission).
    An agent that is seeded costs no query here."""
    if is_seeded(agent.config) or agent.status != "ready": return False
    return seed_one(db, agent.user_id)

def seed_all(db, now=None):
    """Once, when the process starts: seed the agents that existed before proactive checks did, in
    batches until done. This is not a periodic task. An agent that cannot be seeded now is seeded when
    its owner next uses it (seed_if_new) or at the next start.
    Returns the number seeded."""
    if not server_enabled(): return 0
    unseeded = PersonalAgent.config[("heartbeat", "proactive", "seeded")].as_boolean().isnot(True)
    cursor, seeded = "", 0
    while True:
        rows = db.execute(select(PersonalAgent.user_id, PersonalAgent.id).where(PersonalAgent.status == "ready", unseeded,
            PersonalAgent.user_id > cursor).order_by(PersonalAgent.user_id).limit(SEED_BATCH)).all()
        db.rollback()
        for uid, agent_id in rows:
            try:
                seeded += seed_one(db, uid, now)
            except Exception as exc:
                db.rollback()
                log.warning("Proactive seeding failed (%s)", type(exc).__name__)
        if len(rows) < SEED_BATCH: return seeded
        cursor = rows[-1].user_id

def run_now(db, uid, now=None):
    """Start one check at once for the user. The times and the daily limit do not apply."""
    from personal_agent.scheduling.schedules import user_zone
    now = now or time.time()

    def refuse_too_soon(hb):
        if hb.get("manual_at") and now - hb["manual_at"] < MANUAL_INTERVAL_SEC:
            db.rollback()
            raise ValueError("Wait a minute before the next proactive check")

    # As for a scheduled check: what is read is read before the row is locked.
    agent = db.scalar(select(PersonalAgent).where(PersonalAgent.user_id == str(uid)).execution_options(populate_existing=True))
    if agent is None: raise LookupError("Personal Agent not found")
    config = dict(agent.config or {})
    hb = settings(config)
    agent_id, name, state = agent.id, config.get("name"), hb.get("proactive") or {}
    refuse_too_soon(hb)
    db.rollback()
    if state.get("seeded") and not state.get("listed"): _ensure_listed(db, uid, agent_id, name)
    reason = check(db, agent, hb, now, manual=True)
    if reason:
        db.rollback()
        raise ValueError(SKIP_REASONS[reason])
    found = _leads(db, agent, hb, "manual", now, None)
    links = has_news(read_checklist(agent_id))
    db.rollback()
    agent, config, hb = locked(db, uid)
    refuse_too_soon(hb)
    ident = admit(db, agent, HEARTBEAT_KEY_PREFIX + "manual:" + str(int(now * 1000)), int(now), now, manual=True, window="manual", found=found)
    state = dict(hb.get("proactive") or {})
    state["pending"] = {"window": "manual", "attempt": 1, "at": now}
    state.pop("audit_at", None)
    _remember_leads(state, found, now)
    _remember_mail(state, found)
    state["links"] = links
    hb["proactive"], hb["manual_at"] = state, now
    _count(hb, user_zone(config), now)
    store(agent, {**config, "heartbeat": hb})
    db.commit()
    return {"started": True, "message_id": ident}

def settle_proactive(hb, outcome, now):
    """Close the admitted check and return the new state. A check that was dropped or failed leaves its
    window open: due() offers it again while its grace lasts and attempts remain."""
    state = dict(hb.get("proactive") or {})
    pending = state.pop("pending", None)
    if not pending or outcome in ("stale", "failed"): return state
    window, at = pending.get("window"), pending.get("at") or now
    # The time the leads were read: the next probe looks for what is new since then.
    state["last_at"] = at
    if window == "idle": state["idle"] = state.get("idle", 0) + 1
    elif window in ("morning", "evening"): state[window] = True
    elif window == "audit": state["evening"] = True
    if window in ("evening", "audit", "manual"): state["chats_at"] = at
    return state

def record(agent_id, outcome, now=None):
    """Store how a check ended (TURN_OUTCOMES or task outcome)."""
    now = now or time.time()

    def _apply(hb):
        stats = dict(hb.get("stats") or {})
        stats[outcome] = stats.get(outcome, 0) + 1
        state = dict(hb.get("proactive") or {})
        if outcome in TURN_OUTCOMES and state.get("pending"):
            window = state["pending"].get("window")
            state = settle_proactive(hb, outcome, now)
            if window == "audit" and outcome not in ("stale", "failed"): stats["audit_runs"] = stats.get("audit_runs", 0) + 1
            if state.get("seeded"): hb["next_run"] = now
        if outcome in ("alert", "reported"):
            state["reported_at"], state["judged"] = now, False
        elif outcome != "delegated":
            state.pop("audit_at", None)
        if state: hb["proactive"] = state
        hb["stats"], hb["last"] = stats, {"at": now, "outcome": outcome, "reason": None}
        return True, None

    mutate(agent_id, _apply)


def is_stale(row, now=None):
    created = as_utc(row.created_at)
    if created is None: return False
    return ((now or utc_now()) - created).total_seconds() > STALE_SEC


def cleanup(db, now=None):
    """Remove the event rows of quiet checks after a day; their inbox rows go with them. Old drafts go too.
    Returns the number of event rows removed."""
    cutoff = (now or utc_now()) - timedelta(seconds=KEEP_QUIET_SEC)
    # Only the rows to remove are asked for: the ones that stay (a check that told something or started a
    # task) would otherwise fill the batch once there are enough of them, and nothing would go any more.
    decision, tasks = PersonalMessageInbox.decision, PersonalMessageInbox.decision["work_item_ids"].as_string()
    rows = db.execute(select(PersonalMessageInbox, ChatMessage).join(ChatMessage, ChatMessage.message_id == PersonalMessageInbox.message_id)
        .where(PersonalMessageInbox.kind == HEARTBEAT_EVENT, PersonalMessageInbox.status.in_(("done", "failed")),
        PersonalMessageInbox.created_at < cutoff, decision["quiet"].as_boolean().is_(True),
        or_(tasks.is_(None), tasks == "[]")).limit(500)).all()
    for row, message in rows:
        db.delete(row)
        db.delete(message)
    removed = len(rows)
    db.commit()
    try:
        sweep_drafts()
    except Exception as exc:  # noqa: BLE001 - old drafts never stop the cleanup of event rows
        log.warning("Draft cleanup failed (%s)", type(exc).__name__)
    return removed

"""The texts of a proactive check: what its turn reads (prompt_block) and what of its answer counts as
a message (is_quiet_text, is_duplicate)."""

import re
from datetime import timedelta

from core.foundation.db.models import ChatMessage
from core.foundation.infra.time import utc_now
from personal_agent.constants import HEARTBEAT_EVENT
from personal_agent.conversation.conversations import light_messages
from personal_agent.scheduling.proactive_list import checklist_items, read_checklist
from personal_agent.scheduling.proactive_state import change_in
from personal_agent.scheduling.proactive_told import told_block

_CHECKLIST_MAX_CHARS = 4000
# Messages of this window are shown to the check and are not sent again.
_ALERT_WINDOW_SEC = 86400
_RECENT_ALERTS = 3
# A check that cannot call pa_stay_quiet answers with this token instead (as in OpenClaw).
_QUIET_TOKEN = "HEARTBEAT_OK"
# Added once to an agent's first summary. It also reaches IM, so it is text, not a UI key.
_FIRST_NOTE = (
    "这是我每天早晚主动为你留意后发现的事。想调整我留意什么，直接告诉我，或在设置里改主动服务清单。"
)
_FIRST_NOTE_NEWS = "告诉我你平时关注什么，我每天早上帮你留意相关的新动态。"

_FOCUS = {
    "morning": "Morning proactive check: what came in overnight, what is due today.",
    "evening": "Evening proactive check: what is still open from today, what to prepare for tomorrow.",
    "idle": "Idle proactive check: only what is new since the last proactive check.",
    "manual": "The user started this proactive check by hand: go through the whole list now.",
    "audit": "Weekly full proactive check: no leads are given this time. Go through the whole list as in the evening, "
    "review the chats listed below and look at the mail of the last 14 days.",
}
_introduced = set()


def first_summary_note(db, agent_id):
    """One-time introductory sentence appended to an agent's first proactive summary. That it was given is
    written in the caller's transaction, with the summary. The caller holds the conversation already, so this
    never waits for the agent's row: while somebody holds it, a later summary carries the sentence."""
    if agent_id in _introduced:
        return None
    news = "资讯" in checklist_items(read_checklist(agent_id))

    def _apply(hb):
        state = dict(hb.get("proactive") or {})
        note = None
        if not state.get("introduced"):
            hb["proactive"] = {**state, "introduced": True}
            note = _FIRST_NOTE + (_FIRST_NOTE_NEWS if news else "")
        else:
            # Only what is stored is remembered here: the caller's transaction may still fail.
            if len(_introduced) > 10000:
                _introduced.clear()
            _introduced.add(agent_id)
        return note is not None, note

    return change_in(db, agent_id, _apply, skip_locked=True)


def _alerts(db, chat_id, now=None):
    """Proactive messages of the last day, newest first: a check's own, and summaries of its task."""
    since = (now or utc_now()) - timedelta(seconds=_ALERT_WINDOW_SEC)
    rows = db.scalars(
        light_messages()
        .where(
            ChatMessage.chat_id == chat_id,
            ChatMessage.role == "assistant",
            ChatMessage.created_at >= since,
        )
        .order_by(ChatMessage.chat_seq.desc())
        .limit(200)
    ).all()
    return [
        row
        for row in rows
        if (row.extra_data or {}).get(HEARTBEAT_EVENT)
        and not (row.extra_data or {}).get("streaming")
    ]


def is_quiet_text(text):
    """An empty reply, or one that is only the quiet token."""
    return not (text or "").replace(_QUIET_TOKEN, "").strip(" \n\t.。!！")


def normalize(text):
    # The sentence added to an agent's first summary is not part of what the summary says.
    for note in (_FIRST_NOTE_NEWS, _FIRST_NOTE):
        text = (text or "").replace(note, "")
    return re.sub(r"[\W_]+", "", text).lower()


def is_duplicate(db, chat_id, text, exclude=None):
    target = normalize(text)
    return bool(target) and any(
        normalize(row.content) == target
        for row in _alerts(db, chat_id)
        if row.message_id != exclude
    )


_LAST_WORD = (
    "# Before you write\n"
    "A news item is sent only with the full URL of its source page at its end. No URL, no item.\n"
    "An item you would tell the user to ignore is not sent.\n"
    "Internal ids (chat, run and task ids) appear only in tag lines, never in a sentence."
)


def prompt_block(db, agent, payload=None):
    """The check's rules, what this window is about, the user's list, the platform's leads, the matters
    already told and the recent proactive messages. payload is the Trigger's: its window and leads.
    """
    from personal_agent.scheduling import proactive_probe
    from personal_agent.scheduling.schedules import user_zone, zone
    from personal_agent.workspace.prompting import _truncate, prompt_part

    payload = payload or {}
    window, found = payload.get("window"), payload.get("found")
    tz = zone(user_zone(agent.config))
    items = checklist_items(read_checklist(agent.id)) or "(empty)"
    body, _ = _truncate(items, _CHECKLIST_MAX_CHARS)
    lines = [prompt_part("front_event_heartbeat")]
    if _FOCUS.get(window):
        lines += ["", _FOCUS[window]]
    lines += ["", "# HEARTBEAT.md (the user's proactive list)", body]
    # The weekly audit measures what the leads miss: it gets none, only the chats to review.
    if found and window == "audit":
        lines += ["", proactive_probe.render_candidates(found, tz)]
    elif found:
        lines += ["", proactive_probe.render(found, tz)]
    lines += ["", told_block(db, agent)]
    alerts = _alerts(db, agent.chat_id)[:_RECENT_ALERTS]
    lines += ["", "# Your recent proactive messages (do not repeat them)"]
    lines += [
        "- "
        + row.created_at.astimezone(tz).strftime("%m-%d %H:%M")
        + ": "
        + row.content[:300].replace("\n", " ")
        for row in alerts
    ] or ["(none)"]
    # Said last, where it is read last: found in live runs, a rule in the middle of the block is not kept.
    lines += ["", _LAST_WORD]
    return "\n".join(lines)

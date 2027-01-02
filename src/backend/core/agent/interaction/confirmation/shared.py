"""Open confirmations as every API worker sees them, the user's decision and session grants."""

from __future__ import annotations

import hashlib
import json
from urllib.parse import quote

from core.agent.constants import HUMAN_INTERACTION_IDLE_TTL_S
from core.agent.interaction import store as interaction_store
from core.agent.interaction.confirmation import state
from core.foundation.infra import ephemeral
from core.workspace.sandbox.constants import (
    DECISION_ALLOW_SESSION,
    DECISION_CHOICE,
    KIND_DESIGN_PICK,
)


def grant_matches(
    grant: tuple[str, str, str] | list[str], kind: str, logical_path: str, authority: str | None
) -> bool:
    grant_kind, scope, grant_auth = grant
    return (
        grant_auth == (authority or "")
        and grant_kind == kind
        and state.scope_covers(kind, scope, logical_path)
    )


def _public(info):
    """What the page may see of a request: everything but the policy fields."""
    return {k: v for k, v in info.items() if not k.startswith("_")}


async def get_all_pending_shared(chat_id):
    infos = await interaction_store.pending("confirm", chat_id) if chat_id else []
    return [_public(info) for info in infos]


async def pending_by_chat_shared():
    chats = await interaction_store.pending_by_chat("confirm")
    return {chat_id: [_public(info) for info in infos] for chat_id, infos in chats.items()}


async def save_session_grant(chat_id, kind, scope, authority):
    value = json.dumps([kind, scope, authority or ""])
    key = (
        "human-grant:v2:"
        + quote(chat_id, safe="")
        + ":"
        + hashlib.sha256(value.encode()).hexdigest()
    )
    await ephemeral.get_ephemeral_state().put(key, value, ttl=HUMAN_INTERACTION_IDLE_TTL_S)


async def load_session_grants(chat_id):
    store = ephemeral.get_ephemeral_state()
    keys = await store.keys("human-grant:v2:" + quote(chat_id, safe="") + ":")
    return [json.loads(raw) for raw in (await store.get_many(keys)).values()]


async def set_decision_shared(chat_id, confirm_id, decision, option_id=None):
    record = await interaction_store.read("confirm", chat_id, confirm_id)
    if record is None:
        return {"ok": False, "reason": "stale", "error": "该确认已失效"}
    info = record["info"]
    kind = info["kind"]
    if not state.is_valid_decision(kind, decision):
        error = "非法设计选择" if kind == KIND_DESIGN_PICK else "非法确认决定"
        return {"ok": False, "reason": "bad_decision", "error": error}
    if decision == DECISION_CHOICE and str(option_id) not in {
        str(o.get("id")) for o in info.get("options", [])
    }:
        return {"ok": False, "reason": "bad_option", "error": "非法设计选项"}
    payload = {"decision": decision, "option_id": option_id}
    if not await interaction_store.decide("confirm", chat_id, confirm_id, payload):
        return {"ok": False, "reason": "stale", "error": "该确认已失效"}
    cascaded = []
    if decision == DECISION_ALLOW_SESSION:
        scope = state.session_scope(kind, info["logical_path"])
        await save_session_grant(chat_id, kind, scope, info.get("_approval_user_id"))
        for other in await interaction_store.pending("confirm", chat_id):
            if (
                other["kind"] == kind
                and other.get("_approval_user_id") == info.get("_approval_user_id")
                and state.scope_covers(kind, scope, other["logical_path"])
                and await interaction_store.decide("confirm", chat_id, other["confirm_id"], payload)
            ):
                cascaded.append(other["confirm_id"])
    return {
        "ok": True,
        "decision": decision,
        "op": info["op"],
        "logical_path": info["logical_path"],
        "cascaded": cascaded,
    }

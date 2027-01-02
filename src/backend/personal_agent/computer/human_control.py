"""Owner-only desktop takeover. Input itself travels over the live stream (live_stream.py)."""
import asyncio
import base64
import io
import json
import secrets
import time

from core.foundation.db.threads import run_db
from core.foundation.infra.ephemeral import get_ephemeral_state
from personal_agent.computer.computer import cloud_driver, desktop_lease
from personal_agent.constants import COMPUTER_LEASE_TTL_S, COMPUTER_TOPIC

PREVIEW_SIZE = (360, 225)
PREVIEW_TTL = 15

def owner(svc):
    agent = svc.identity.agent()
    if not agent or agent.computer_status != "ready": raise ValueError("Cloud computer is not ready")
    return agent

def keys(agent_id, token):
    """The desktop lease shared with the agent, and this owner's control session."""
    return desktop_lease(agent_id), "pa:human:" + agent_id + ":" + token

async def begin(svc):
    agent = await run_db(owner, svc)
    token = secrets.token_urlsafe(32)
    lease, session = keys(agent.id, token)
    state = get_ephemeral_state()
    if not await state.hold(lease, token, ttl=COMPUTER_LEASE_TTL_S): raise ValueError("Cloud computer is currently in use")
    await state.put(session, agent.user_id, ttl=COMPUTER_LEASE_TTL_S)
    return {"token": token}

async def refresh(agent_id, user_id, token):
    """Extend control while the owner's stream is open. False when control has ended."""
    lease, session = keys(agent_id, token)
    state = get_ephemeral_state()
    return (await state.get(session) == user_id and await state.hold(lease, token, ttl=COMPUTER_LEASE_TTL_S)
            and await state.compare_exchange(session, user_id, user_id, ttl=COMPUTER_LEASE_TTL_S))

async def end(svc, token):
    agent = await run_db(svc.identity.agent)
    if not agent: raise LookupError("Personal Agent not found")
    lease, session = keys(agent.id, token)
    state = get_ephemeral_state()
    # Only the session owner can end it: another user's token names a session they do not hold.
    if await state.get(session) == svc.user_id:
        await state.drop(session)
        await state.release(lease, token)
        # The owner may have changed the screen while in control.
        await screen_changed(agent.id, svc.user_id)
    return {"released": True}

def thumbnail(image_base64):
    from PIL import Image
    image = Image.open(io.BytesIO(base64.b64decode(image_base64))).convert("RGB")
    image.thumbnail(PREVIEW_SIZE)
    data = io.BytesIO()
    image.save(data, format="JPEG", quality=70)
    return "data:image/jpeg;base64," + base64.b64encode(data.getvalue()).decode()

def _preview_key(agent_id):
    return "pa:preview:" + agent_id


async def screen_changed(agent_id, user_id, image_base64=None):
    """The cloud screen changed: keep the screen the change left behind as the thumbnail, or drop
    the stale one, and tell the owner's open pages. Pages fetch the thumbnail on this signal
    instead of on a timer, so an idle computer is never photographed. Never fails the caller."""
    from core.foundation.infra.logging import get_logger
    from personal_agent.conversation.live import announce
    try:
        state = get_ephemeral_state()
        if image_base64:
            result = {"image": await asyncio.to_thread(thumbnail, image_base64), "taken_at": time.time()}
            await state.put(_preview_key(agent_id), json.dumps(result), ttl=PREVIEW_TTL)
        else:
            await state.drop(_preview_key(agent_id))
        announce([user_id], [COMPUTER_TOPIC])
    except Exception as exc:  # noqa: BLE001 - a missed thumbnail must not fail the action
        get_logger(__name__).warning("pa_preview_refresh_failed", error=type(exc).__name__)


async def preview(svc):
    """A cached thumbnail. Read-only: it never takes the desktop lease, so the agent keeps working."""
    agent = await run_db(owner, svc)
    state = get_ephemeral_state()
    key = _preview_key(agent.id)
    cached = await state.get(key)
    if cached: return json.loads(cached)
    frame = await cloud_driver({"box": agent.sandbox_session_id}, svc.user_id, {"type": "observe"})
    result = {"image": await asyncio.to_thread(thumbnail, frame["image_base64"]), "taken_at": time.time()}
    await state.put(key, json.dumps(result), ttl=PREVIEW_TTL)
    return result

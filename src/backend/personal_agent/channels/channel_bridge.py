"""IM channels (DingTalk, Lark, WeChat, WeCom, Slack) as another entry to the one Personal Agent conversation.

Inbound: a message from a bot that the owner gave to Personal Agent goes into the normal
message inbox. Outbound: an assistant reply for that message, or for a task it created,
is sent back to the same IM conversation through a durable outbox on the message row.
"""
import asyncio
import dataclasses
import logging
import posixpath
import re
import time
import uuid

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import OperationalError

from core.foundation.db.engine import SessionLocal
from core.foundation.db.threads import run_in_session
from core.foundation.db.models import Artifact, ChatMessage, ChatSession
from core.foundation.infra.time import as_utc
from personal_agent import access
from personal_agent.channels import owner_binding
from personal_agent.channels.owner_binding import access as channel_access
from personal_agent.context import AgentContext
from personal_agent.models import PersonalAgent, PersonalMessageTask, PersonalWorkItem
from personal_agent.constants import ACK_PLACEHOLDER, CHANNEL_MARKER, FILE_MAX_BYTES, NOT_LISTED_REPLY

log = logging.getLogger(__name__)
SUPPORTED = ("dingtalk", "lark", "weixin", "wecom", "slack")
MAX_ATTEMPTS = 6
# A failed send waits 5 s, then twice as long each time, up to five minutes.
RETRY_BASE_SEC, RETRY_MAX_SEC = 5, 300
DELIVERY_LEASE_SEC = 180
SEND_TIMEOUT_SEC = 60
# Bots the outbox writes to side by side.
_PARALLEL_BOTS = 8
FILE_LINK = re.compile(r"(?<![A-Za-z0-9_:/.-])/(?:api/)?files/([A-Za-z0-9_-]+)(?![A-Za-z0-9_/-])")

class OutputUnavailable(ValueError):
    """A deleted, forbidden or oversized output cannot be retried."""

def _chat_agent(db, chat_id):
    """The agent whose IM conversation or main conversation this is, or None."""
    session = db.get(ChatSession, chat_id)
    ident = (session.extra_data or {}).get(CHANNEL_MARKER) if session else None
    return db.get(PersonalAgent, ident) if ident else db.scalar(select(PersonalAgent).where(PersonalAgent.chat_id == chat_id))

def exported_artifact(db, chat_id, artifact_id):
    """Resolve only this owner's Personal Agent outputs; never fetch reply URLs."""
    agent = _chat_agent(db, chat_id)
    item = db.get(Artifact, artifact_id)
    if not agent or not item or item.user_id != agent.user_id or item.chat_id != chat_id:
        return None
    meta = item.extra_data or {}
    task = db.get(PersonalWorkItem, meta.get("personal_work_item_id")) if meta.get("personal_work_item_id") else None
    if (item.deleted_at or not item.storage_key or item.size_bytes > FILE_MAX_BYTES
            or meta.get("source") != "ai_generated" or not task or task.agent_id != agent.id):
        return None
    return item

def load_file(chat_id, artifact_id):
    from core.workspace.files.storage import get_storage
    with SessionLocal() as db:
        item = exported_artifact(db, chat_id, artifact_id)
        if item is None:
            raise OutputUnavailable("Personal Agent output is no longer available")
        key, mime = item.storage_key, item.mime_type or "application/octet-stream"
        name = posixpath.basename((item.extra_data or {}).get("original_filename") or item.filename)
    content = get_storage().download_bytes(key)
    if len(content) > FILE_MAX_BYTES:
        raise OutputUnavailable("Personal Agent output exceeds 20 MiB")
    return content, name, mime

def connected(conn, user_id):
    """Hugo answers every bot its owner bound for the main agent: one not tied to a sub-agent."""
    return bool(conn and conn.owner_user_id == str(user_id) and conn.agent_id is None and conn.channel_type in SUPPORTED)

def connected_bots(db, user_id, enabled_only=False):
    """The owner's bots Hugo answers."""
    from integrations.channels.service import ChannelService
    return [conn for conn in ChannelService(db).list_bots(str(user_id), main_only=True)
            if connected(conn, user_id) and (conn.enabled or not enabled_only)]

def connected_ids(db, user_id, enabled_only=False):
    return {conn.channel_id for conn in connected_bots(db, user_id, enabled_only)}

def handled_by_agent(db, conn):
    """True when Hugo answers this bot."""
    agent = db.scalar(select(PersonalAgent).where(PersonalAgent.user_id == conn.owner_user_id))
    # Without the permission the bot answers as an ordinary channel bot again.
    return bool(agent and connected(conn, conn.owner_user_id) and access.allowed(db, conn.owner_user_id))

def pack(msg):
    data = dataclasses.asdict(msg)
    data.pop("raw", None)
    return data

def unpack(data):
    from integrations.channels.protocol import InboundMsg
    fields = {field.name for field in dataclasses.fields(InboundMsg)}
    return InboundMsg(**{key: value for key, value in data.items() if key in fields})

def _channel_chat(db, conn, msg):
    """What msg may do (see owner_binding.admission), and the conversation it goes to.

    Only the owner's messages and group context get a conversation: a stranger's private
    message leaves nothing behind in the owner's account."""
    from personal_agent.conversation.conversations import channel_session
    from personal_agent.identity.config import locked_agent
    svc = AgentContext(db, conn.owner_user_id)
    svc.identity.ensure()
    agent = locked_agent(db, svc.user_id)
    config = dict(agent.config or {})
    verdict = owner_binding.admission(config, conn.channel_id, msg)
    if config != (agent.config or {}): agent.config = config
    chat_id = None
    if verdict in ("owner", "context"):
        chat_id = channel_session(db, agent, conn, msg).chat_id
    db.commit()
    return chat_id, verdict

def _admit_message(db, owner_id, chat_id, text, key, file_ids, origin, msg):
    from personal_agent.channels.im_actions import quoted, route_quoting
    from personal_agent.conversation.message_routing import admit
    svc = AgentContext(db, owner_id, chat_id)
    # A reply to one of the agent's messages, or an approval answer, needs no model to route.
    agent = svc.identity.agent()
    target = quoted(db, agent, chat_id, msg)
    intent, ids = route_quoting(db, agent, text, msg, target, from_owner=True)
    # The quoted message goes along: when the agent decides (auto), it sees which task the reply is about.
    admit(svc, text, key, file_ids, ids, intent, reply_to=target.message_id if target is not None else None,
          extra={"origin": "channel", "channel_origin": origin})

def _record_context(db, owner_id, chat_id, text, key, origin):
    """Someone other than the owner in a group: kept as context for the owner's next message.

    No inbox row, so nothing wakes the agent, and nothing is sent back to the group."""
    from personal_agent.identity.config import locked_agent
    svc = AgentContext(db, owner_id, chat_id)
    agent = locked_agent(db, owner_id)
    if db.scalar(select(ChatMessage.message_id).where(ChatMessage.chat_id == chat_id,
                 ChatMessage.extra_data["request_key"].as_string() == key).limit(1)):
        db.commit()
        return
    message = svc.conversation.append(agent, "user", text, None, key)
    message.extra_data = {**message.extra_data, "origin": "channel", "context_only": True, "channel_origin": origin}
    db.commit()

async def _acknowledge(conn, msg, adapter):
    """Send the placeholder; its message ID, or None. The reply edits it in place, or recalls it (im_actions.send_first)."""
    try:
        send = getattr(adapter, "send_placeholder", None) or adapter.send_text
        sent = await send(conn, msg, ACK_PLACEHOLDER)
        return sent.message_id if sent.success else None
    except Exception:  # noqa: BLE001 - a missing acknowledgement must not drop the message
        log.debug("Personal channel acknowledgement failed", exc_info=True)
        return None

# A deadlock PostgreSQL broke, and a lock wait that ran out (SQLSTATE).
_CONTENTION = {"40P01", "55P03"}

async def _store(fn, *args):
    """run_in_session, tried once more when it lost against another transaction: the platform does not send
    the message again, and the user was already told that it arrived. Admission is idempotent by its key."""
    try:
        return await run_in_session(fn, *args)
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) not in _CONTENTION: raise
        log.warning("Personal channel message met a lock conflict; trying again (%s)", type(exc.orig).__name__)
        return await run_in_session(fn, *args)

async def admit_inbound(conn, msg, adapter):
    """Store the IM message in the Personal Agent conversation. The worker answers it later."""
    from integrations.channels.inbound_attachments import ingest_attachments as _ingest_attachments
    from integrations.channels.inbound_observation import speaker_label as _speaker_label
    chat_id, verdict = await _store(_channel_chat, conn, msg)
    if verdict == "unlisted":
        log.info("Personal channel private message while no account is listed channel=%s", conn.channel_id)
        try:
            await adapter.send_text(conn, msg, NOT_LISTED_REPLY)
        except Exception:  # noqa: BLE001 - the reply is a courtesy
            log.debug("Personal channel not-listed reply failed", exc_info=True)
        return
    if verdict == "drop":
        log.info("Personal channel private message from a non-owner dropped channel=%s", conn.channel_id)
        return
    key = "channel:" + conn.channel_id + ":" + (msg.message_id or uuid.uuid4().hex)
    if verdict == "context":
        # Their files are not downloaded into the owner's storage; the names are enough context.
        names = "、".join(str(item.get("name") or "") for item in msg.attachments or [])
        text = (msg.text or "").strip() or ("[发送了文件] " + names)
        origin = {"channel_id": conn.channel_id, "channel_type": conn.channel_type, "msg": pack(msg), "placeholder_id": None}
        log.info("Personal channel group message from a non-owner kept as context channel=%s", conn.channel_id)
        await _store(_record_context, conn.owner_user_id, chat_id,
                     (_speaker_label(msg) + "：" + text)[:20000], key[:100], origin)
        return
    # Files download while the acknowledgement goes out; the message is admitted once both are known.
    async with asyncio.TaskGroup() as group:
        acknowledged = group.create_task(_acknowledge(conn, msg, adapter))
        ingested = group.create_task(_ingest_attachments(adapter, conn, conn.owner_user_id, chat_id, msg))
    placeholder, files = acknowledged.result(), ingested.result()
    text = (msg.text or "").strip() or ("[收到文件] " + "、".join(item.get("name", "") for item in files))
    if msg.chat_type == "group": text = _speaker_label(msg) + "：" + text
    # "owner" lets messages nobody asked for (home_origin) go only to a conversation the owner wrote in.
    origin = {"channel_id": conn.channel_id, "channel_type": conn.channel_type, "msg": pack(msg),
              "placeholder_id": placeholder, "owner": True, "sender_keys": owner_binding.sender_keys(msg)}
    await _store(_admit_message, conn.owner_user_id, chat_id, text[:20000], key[:100],
                 [item["file_id"] for item in files if item.get("file_id")][:10], origin, msg)

def origin_of(db, task_id=None, message_id=None):
    """The IM conversation that started a task, or that sent one message."""
    if task_id and not message_id:
        message_id = db.scalar(select(PersonalMessageTask.message_id).where(
            PersonalMessageTask.work_item_id == task_id, PersonalMessageTask.relation == "goal").limit(1))
    if not message_id: return None
    row = db.get(ChatMessage, message_id)
    return (row.extra_data or {}).get("channel_origin") if row else None

def home_origin(db, chat_id):
    """The direct IM conversation for messages nobody asked for (proactive summaries, scheduled results):
    the owner's latest one-to-one message to the bot they chose, or, with no bot chosen, to any connected
    bot. None when the owner chose the web only ("none"), or without such a conversation."""
    agent = db.scalar(select(PersonalAgent).where(PersonalAgent.chat_id == chat_id))
    if not agent: return None
    config = agent.config or {}
    channel = (config.get("heartbeat") or {}).get("channel_id")
    if channel == "none": return None
    # Only an enabled bot Hugo answers: the only kind delivery can write to.
    ids = connected_ids(db, agent.user_id, enabled_only=True)
    if not ids or (channel and channel not in ids): return None
    # No bot chosen: the bot of the owner's latest direct chat.
    rows = db.execute(select(ChatMessage.extra_data, ChatMessage.created_at).join(ChatSession, ChatSession.chat_id == ChatMessage.chat_id).where(
        ChatSession.user_id == agent.user_id, ChatMessage.role == "user",
        or_(ChatMessage.chat_id == chat_id, ChatSession.extra_data[CHANNEL_MARKER].as_string() == agent.id))
        .order_by(ChatMessage.created_at.desc(), ChatMessage.message_id.desc()).limit(200)).all()
    for row in rows:
        origin = (row.extra_data or {}).get("channel_origin") or {}
        if (origin.get("channel_id") not in ids or (channel and origin["channel_id"] != channel)
                or (origin.get("msg") or {}).get("chat_type") == "group"
                or not origin.get("owner") or not row.created_at):
            continue
        # Never a group, and only an account listed now, written in since it was listed: an alert is for the owner only.
        entry = owner_binding.listed(config, origin["channel_id"], origin.get("sender_keys") or [])
        if entry and as_utc(row.created_at).timestamp() >= entry["added_at"]:
            return origin
    return None

def mark_for_delivery(db, message, task_id=None, reply_to=None, home=False):
    """Queue one assistant message for the IM conversation that started it, or for the home bot."""
    origin = origin_of(db, task_id, reply_to)
    if not origin and home: origin = home_origin(db, message.chat_id)
    if origin:
        metadata = message.extra_data or {}
        candidates = (metadata.get("artifact_ids", []) if metadata.get("delivery")
                      else FILE_LINK.findall(message.content or ""))
        file_ids = []
        for ident in dict.fromkeys(candidates):
            item = exported_artifact(db, message.chat_id, ident)
            # A finish/report may mention an already delivered file; its original
            # delivery message alone owns the native attachment send.
            owner = (item.extra_data or {}).get("delivery_message_id") if item else None
            if item and (not owner or owner == message.message_id): file_ids.append(ident)
        delivery = {"origin": origin, "status": "pending", "attempts": 0, "file_ids": file_ids}
        # Only the direct answer to an IM message takes over that message's placeholder.
        if reply_to and origin.get("placeholder_id"): delivery["placeholder_id"] = origin["placeholder_id"]
        message.extra_data = {**metadata, "channel_delivery": delivery}

async def send_text(conn, msg, text, sent_chunks=0, record=None, placeholder=None, sent_ids=()):
    """Persist each successful chunk, and its channel message ID, before attempting the next one.

    The first chunk replaces the placeholder of the message it answers, when there is one."""
    from integrations.channels.markdown import strip_citation_markers
    from integrations.channels.protocol import chunk_text
    from integrations.channels.registry import get_adapter
    adapter = get_adapter(conn.channel_type)
    text = strip_citation_markers(text)
    send = getattr(adapter, "send_markdown", None) if adapter.caps.supports_markdown else None
    prepare = getattr(adapter, "prepare_markdown", None)
    if send and callable(prepare): text = prepare(text)
    chunks = chunk_text(text, adapter.caps.max_message_len)
    ids = list(sent_ids)
    for index, chunk in enumerate(chunks):
        if index < sent_chunks: continue
        if record: await record()
        if index == 0 and placeholder:
            from personal_agent.channels.im_actions import send_first
            result = await send_first(adapter, conn, msg, chunk, placeholder, send or adapter.send_text)
        else:
            result = await (send or adapter.send_text)(conn, msg, chunk)
        if not result.success: return False
        if result.message_id: ids.append(result.message_id)
        # message_id (the first) is queryable: a quoted reply finds the message by it.
        if record: await record(text_chunks_sent=index + 1, message_ids=ids, **({"message_id": ids[0]} if ids else {}))
    return True

def delivery_allowed(chat_id, conn):
    with SessionLocal() as db:
        agent = _chat_agent(db, chat_id)
        return bool(agent and conn and agent.user_id == conn.owner_user_id
                    and connected(conn, agent.user_id) and access.allowed(db, agent.user_id))

def connection(channel_id):
    """An enabled bot connection, detached with its credentials loaded, or None."""
    from integrations.channels.repository import ChannelConnectionRepository
    with SessionLocal() as db:
        conn = ChannelConnectionRepository(db).get_by_id(channel_id)
        if conn is None or not conn.enabled: return None
        _ = conn.config
        db.expunge(conn)
        return conn

class DeliveryLost(RuntimeError):
    """A new worker owns this outbox row; the old worker must stop."""

def save_delivery(db, row, delivery):
    # SQLite ignores FOR UPDATE. CAS also fences simultaneous desktop workers and
    # prevents replacing unrelated metadata written since this row was read (#243).
    changed = db.execute(update(ChatMessage).where(
        ChatMessage.message_id == row.message_id, ChatMessage.extra_data == row.extra_data
    ).values(extra_data={**row.extra_data, "channel_delivery": delivery})
      .execution_options(synchronize_session=False)).rowcount
    if changed != 1: raise DeliveryLost()
    db.commit()

def claim_delivery(ident):
    """Claim under a row lock so independent backend workers cannot both send."""
    with SessionLocal() as db:
        row = db.scalar(select(ChatMessage).where(ChatMessage.message_id == ident).with_for_update())
        if row is None: return None
        delivery = dict((row.extra_data or {}).get("channel_delivery") or {})
        now = time.time()
        if delivery.get("status") != "pending" and not (
                delivery.get("status") == "sending" and delivery.get("lease_until", 0) < now):
            return None
        if delivery.get("attempts", 0) >= MAX_ATTEMPTS:
            delivery["status"] = "failed"
            save_delivery(db, row, delivery)
            return None
        delivery.update(status="sending", token=uuid.uuid4().hex, lease_until=now + DELIVERY_LEASE_SEC,
                        attempts=delivery.get("attempts", 0) + 1)
        try:
            save_delivery(db, row, delivery)
        except DeliveryLost:
            return None
        return row.chat_id, row.content, delivery

def record_delivery(ident, token, **changes):
    with SessionLocal() as db:
        row = db.scalar(select(ChatMessage).where(ChatMessage.message_id == ident).with_for_update())
        current = dict((row.extra_data or {}).get("channel_delivery") or {}) if row else {}
        if (current.get("token") != token or current.get("status") != "sending"
                or current.get("lease_until", 0) <= time.time()):
            raise DeliveryLost()
        current.update(changes, at=time.time(), lease_until=time.time() + DELIVERY_LEASE_SEC)
        save_delivery(db, row, current)

async def deliver_pending(limit=20):
    """Deliver each text/file once after its receipt, with bounded, leased retries.

    A crash after external acceptance but before storing its receipt can duplicate that
    part: the channel APIs do not provide a shared transaction or idempotency key.
    """
    def pending():
        with SessionLocal() as db:
            state = ChatMessage.extra_data["channel_delivery"]
            now = time.time()
            return list(db.execute(select(ChatMessage.message_id, state["origin"]["channel_id"].as_string()).where(
                ChatMessage.chat_id.startswith("pa_chat_"), ChatMessage.role == "assistant",
                or_(and_(state["status"].as_string() == "pending",
                         or_(state["due"].as_float().is_(None), state["due"].as_float() <= now)),
                    and_(state["status"].as_string() == "sending",
                         state["lease_until"].as_float() < now))
            ).order_by(ChatMessage.chat_seq).limit(limit)).all())

    # Messages of one bot go out one after another, in order; a slow or broken bot holds up no other.
    bots = {}
    for ident, channel_id in await asyncio.to_thread(pending): bots.setdefault(channel_id, []).append(ident)
    gate = asyncio.Semaphore(_PARALLEL_BOTS)

    async def deliver(idents):
        async with gate: await _deliver_in_order(idents)

    results = await asyncio.gather(*(deliver(idents) for idents in bots.values()), return_exceptions=True)
    from personal_agent.channels.im_actions import recall_pending
    await recall_pending()
    # A bot whose loop broke ends the cycle as failed, after the others are done.
    for result in results:
        if isinstance(result, BaseException): raise result

async def _deliver_in_order(idents):
    for ident in idents:
        claimed = await asyncio.to_thread(claim_delivery, ident)
        if claimed is None: continue
        chat_id, text, delivery = claimed
        origin, token = delivery["origin"], delivery["token"]

        async def record(**changes):
            await asyncio.to_thread(record_delivery, ident, token, **changes)

        try:
            conn = await asyncio.to_thread(connection, origin["channel_id"])
            if not await asyncio.to_thread(delivery_allowed, chat_id, conn):
                await record(status="skipped")
                continue
            if not delivery.get("text_sent"):
                async with asyncio.timeout(SEND_TIMEOUT_SEC):
                    ok = await send_text(conn, unpack(origin["msg"]), text,
                                         delivery.get("text_chunks_sent", 0), record,
                                         delivery.get("placeholder_id"), delivery.get("message_ids") or ())
                if not ok: raise RuntimeError("Personal channel text delivery failed")
                await record(text_sent=True)
            from integrations.channels.registry import get_adapter
            sent = list(delivery.get("sent_file_ids") or [])
            failed = list(delivery.get("failed_file_ids") or [])
            retry = False
            for file_id in delivery.get("file_ids", []):
                if file_id in sent or file_id in failed: continue
                # Configuration can change while earlier files are being uploaded.
                conn = await asyncio.to_thread(connection, origin["channel_id"])
                if not await asyncio.to_thread(delivery_allowed, chat_id, conn):
                    await record(status="skipped")
                    break
                await record()
                try:
                    async with asyncio.timeout(SEND_TIMEOUT_SEC):
                        content, name, mime = await asyncio.to_thread(load_file, chat_id, file_id)
                        push = getattr(get_adapter(conn.channel_type), "push_file", None)
                        if not callable(push):
                            raise RuntimeError("Personal channel does not support files")
                        result = await push(conn, unpack(origin["msg"]), content, name, mime)
                    if not result.success:
                        log.warning("Personal file delivery rejected message=%s file=%s kind=%s",
                                    ident, file_id, result.error_kind)
                        retry = True
                        continue
                    sent.append(file_id)
                    await record(sent_file_ids=list(sent))
                except OutputUnavailable:
                    failed.append(file_id)
                    await record(failed_file_ids=list(failed))
                    log.warning("Personal file unavailable message=%s file=%s", ident, file_id)
                except DeliveryLost:
                    raise
                except Exception as exc:  # noqa: BLE001 - one failure must not starve other outputs
                    log.warning("Personal file delivery failed message=%s file=%s (%s)",
                                ident, file_id, type(exc).__name__)
                    retry = True
            else:
                status = ("pending" if retry and delivery["attempts"] < MAX_ATTEMPTS
                          else "failed" if retry or failed else "sent")
                await record(status=status, **retry_at(delivery) if status == "pending" else {})
        except DeliveryLost:
            continue
        except Exception as exc:  # noqa: BLE001 - bounded retry, without leaking channel credentials
            log.warning("Personal channel delivery failed message=%s (%s)", ident, type(exc).__name__)
            try:
                again = delivery["attempts"] < MAX_ATTEMPTS
                await record(status="pending" if again else "failed", **retry_at(delivery) if again else {})
            except DeliveryLost:
                pass

def retry_at(delivery):
    """When a failed send is tried again: backoff doubles from RETRY_BASE_SEC."""
    return {"due": time.time() + min(RETRY_MAX_SEC, RETRY_BASE_SEC * 2 ** max(0, delivery.get("attempts", 1) - 1))}

def retry_delivery(db, agent, message_id):
    """Send a failed delivery again, from where it stopped."""
    from personal_agent.conversation.conversations import require_session
    row = db.scalar(select(ChatMessage).where(ChatMessage.message_id == message_id).with_for_update())
    delivery = dict(((row.extra_data or {}).get("channel_delivery") or {}) if row else {})
    if row is None or delivery.get("status") != "failed": raise LookupError("Delivery not found")
    require_session(db, agent, row.chat_id)
    delivery.update(status="pending", attempts=0, due=None, failed_file_ids=[])
    row.extra_data = {**row.extra_data, "channel_delivery": delivery}
    db.commit()
    return {"message_id": message_id, "status": "pending"}

def bots(db, uid):
    """The owner's bots Hugo answers, with who may instruct each one."""
    from integrations.channels.service import bot_to_dict
    agent = db.scalar(select(PersonalAgent).where(PersonalAgent.user_id == str(uid)))
    config = (agent.config or {}) if agent else {}
    result = []
    for conn in connected_bots(db, uid):
        item = bot_to_dict(conn)
        result.append({"channel_id": item["channel_id"], "channel_type": item["channel_type"],
            "display_name": item.get("display_name"), "enabled": item.get("enabled"),
            "status": item.get("status"), "access": channel_access(config, item["channel_id"])})
    return result

def _own_bot(db, uid, channel_id):
    if channel_id not in connected_ids(db, uid): raise LookupError("Bot not found")


def allow_account(db, uid, channel_id, *, key=None, sender_id=None):
    """List an account that may instruct this bot: a recent private sender (key), or a typed ID."""
    from personal_agent.identity.config import update_config
    _own_bot(db, uid, channel_id)
    if key:
        change = lambda config: owner_binding.add_recent(config, channel_id, key)
    else:
        channel_type = next(item["channel_type"] for item in bots(db, uid) if item["channel_id"] == channel_id)
        keys = owner_binding.typed_keys(channel_type, sender_id)
        change = lambda config: owner_binding.add(config, channel_id, keys=keys, sender_id=(sender_id or "").strip())
    update_config(db, uid, change)
    return bots(db, uid)

def remove_account(db, uid, channel_id, key):
    from personal_agent.identity.config import update_config
    _own_bot(db, uid, channel_id)
    update_config(db, uid, lambda config: owner_binding.remove(config, channel_id, key))
    return bots(db, uid)

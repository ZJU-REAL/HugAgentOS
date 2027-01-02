"""Channel observation responsibilities."""
from __future__ import annotations
from typing import Any, Dict, List, Optional, Tuple
from integrations.channels.protocol import HistoryItem, InboundMsg
from core.foundation.db.models import ChatSession
from integrations.channels.models import ChannelConnection
import logging
from integrations.channels.constants import OBSERVE_FILE_INDEX_MAX, OBSERVE_MAX, OBSERVE_TEXT_MAX
logger = logging.getLogger(__name__)
from integrations.channels import inbound_sessions

def speaker_label(msg: InboundMsg) -> str:
    """Label the speaker in group scenarios (no directory lookup; falls back to existing fields)."""
    return (msg.sender_name or (msg.sender_id or "")[-6:] or "用户")


async def resolve_addressed(adapter, conn: ChannelConnection, msg: InboundMsg) -> bool:
    """Is this message aimed at the bot? Adapters that cannot decide synchronously defer here.

    Fails open (True) on any resolver error or when the adapter has no resolver at all, so
    channels that never learned about group listening (WeCom / WeChat) keep behaving exactly
    as before.
    """
    if msg.addressed_to_bot is not None:
        return bool(msg.addressed_to_bot)
    resolver = getattr(adapter, "resolve_addressed", None)
    if resolver is None:
        return True
    try:
        return bool(await resolver(conn, msg))
    except Exception:  # noqa: BLE001
        logger.debug("[channels] @ 判定失败，按「已被 @」处理 channel_id=%s", conn.channel_id, exc_info=True)
        return True


def observe_text(msg: InboundMsg | HistoryItem) -> str:
    """The bystander message's own text, truncated. Attachments are handled separately."""
    text = (msg.text or "").strip()
    if len(text) > OBSERVE_TEXT_MAX:
        text = text[:OBSERVE_TEXT_MAX] + "…"
    return text


def observe_attachment_refs(msg: InboundMsg | HistoryItem) -> List[Dict[str, Any]]:
    """Attachment handles for a bystander message — recorded, never downloaded.

    Eagerly downloading everything a group shares would pull the whole group's file traffic
    into our storage: large I/O and a far wider privacy footprint than reading text. Keeping
    the key costs nothing and makes this lazy loading: the model asks for a file by key via
    ``channel_read_attachment`` only when it decides the file matters.
    """
    return [
        {"kind": a.get("kind") or "file", "key": a.get("key") or "", "name": a.get("name") or ""}
        for a in (msg.attachments or [])
        if a.get("key")
    ]


def observation(
    speaker: str, item: InboundMsg | HistoryItem
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """Buffer entry and file-index entries for one message; the entry is None when it is empty."""
    text = observe_text(item)
    refs = observe_attachment_refs(item)
    if not text and not refs:
        return None, {}
    entry: Dict[str, Any] = {"n": speaker, "t": text}
    if refs:
        entry["a"] = refs
    files = {
        ref["key"]: {
            "name": ref["name"], "kind": ref["kind"],
            "message_id": item.message_id, "raw": dict(item.raw or {}),
        }
        for ref in refs
    }
    return entry, files


def observe_message(db, conn: ChannelConnection, msg: InboundMsg) -> None:
    """Record a bystander group message into the session's observation buffer. No agent run, no reply.

    The buffer lives in ``ChatSession.extra_data`` rather than being written as real session
    messages, for three reasons: it stays bounded (a quiet group can't inflate history), it
    avoids long runs of consecutive user-role turns in the model's message list, and draining
    it into the triggering turn keeps the group log in one coherent block instead of scattered
    fragments.
    """
    entry, files = observation(speaker_label(msg), msg)
    if entry is None:
        return
    session = inbound_sessions.find_or_create_session(db, conn, msg)
    record_observed_batch(db, session, [entry], files)


def record_observed_batch(
    db, session: ChatSession, items: List[Dict[str, Any]], file_index: Dict[str, Any]
) -> None:
    """Append messages to the observation buffer + file index, respecting the caps.

    The file index outlives the buffer: the buffer is drained into a prompt on the next @, but
    the model may only decide to open a file several turns later. Keyed by attachment key, it
    stores what the adapter needs to fetch the bytes (Lark resolves resources by message_id,
    DingTalk by the robotCode in raw) so none of that plumbing has to appear in the prompt.
    """
    meta = _locked_metadata(db, session)
    buf = list(meta.get("observed") or [])
    buf.extend(items)
    patch: Dict[str, Any] = {"observed": buf[-OBSERVE_MAX:]}
    if file_index:
        index = dict(meta.get("observed_files") or {})
        for key, entry in file_index.items():
            index.pop(key, None)  # re-insert so recency ordering stays correct
            index[key] = entry
        while len(index) > OBSERVE_FILE_INDEX_MAX:
            index.pop(next(iter(index)))
        patch["observed_files"] = index
    inbound_sessions.update_metadata(db, session, patch)


def _locked_metadata(db, session: ChatSession) -> Dict[str, Any]:
    """The stored metadata, held until the commit: the next buffer depends on the current one."""
    db.refresh(session, with_for_update=True)
    return dict(session.extra_data or {})


def drain_observed(db, session: ChatSession) -> List[Dict[str, Any]]:
    """Take and clear the observation buffer (it is folded into the turn being started)."""
    buf = list(_locked_metadata(db, session).get("observed") or [])
    if not buf:
        db.commit()
        return []
    inbound_sessions.update_metadata(db, session, {"observed": []})
    return buf


def render_observed_line(item: Dict[str, Any]) -> str:
    """One group-log line: ``speaker：text [文件：name｜key=…]``.

    Attachment keys are rendered inline so the model can pass one straight to
    ``channel_read_attachment``. The files themselves were never downloaded — the key is the
    only handle that exists, which is exactly why it has to reach the prompt.
    """
    parts = [item.get("t") or ""]
    for ref in item.get("a") or []:
        label = "图片" if ref.get("kind") == "image" else "文件"
        parts.append(f"[{label}：{ref.get('name') or '未命名'}｜key={ref.get('key')}]")
    return f"{item.get('n', '用户')}：{' '.join(p for p in parts if p)}"


def render_observed_block(items: List[Dict[str, Any]]) -> str:
    """Render the buffer as a context preamble for the triggering message.

    Explicitly labelled as background and marked do-not-reply, otherwise the model treats the
    group log as a list of pending requests and tries to answer every line.
    """
    lines = "\n".join(render_observed_line(it) for it in items)
    hint = (
        "\n（其中带 key= 的文件并未下载，只有句柄。确有需要时用 "
        "channel_read_attachment(file_key=\"…\") 取回再读，不要凭文件名臆测内容。）"
        if any(it.get("a") for it in items) else ""
    )
    return (
        "【群聊上下文】以下是你被 @ 之前群里的近期对话，仅供你理解背景，"
        "不要逐条回复，也不要在回复中复述：\n"
        f"{lines}{hint}\n"
        "【以下才是本次需要你处理的消息】\n"
    )

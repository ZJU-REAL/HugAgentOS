"""Channel inbound responsibilities."""
from __future__ import annotations
import asyncio
import time
from typing import Optional
import core.chat.runtime.admission as admission
from integrations.channels.constants import BUSY_POLL_S, BUSY_WAIT_S
from integrations.channels.protocol import InboundMsg
from integrations.channels.registry import current_relay_adapter, get_adapter
from core.db.engine import SessionLocal
from integrations.channels.models import ChannelConnection
from integrations.channels.repository import ChannelConnectionRepository
import logging
from core.db.threads import run_db, run_in_session
logger = logging.getLogger(__name__)
from integrations.channels import inbound_attachments
from integrations.channels import inbound_delivery
from integrations.channels import inbound_history
from integrations.channels import inbound_observation
from integrations.channels import inbound_sessions
from integrations.channels import inbound_state

def module_route(db, conn: ChannelConnection):
    """The admit hook of the first enabled module that claims this bot, if any."""
    from core.harness.registry import channel_routes

    for handles, admit in channel_routes():
        if handles(db, conn):
            return admit
    return None


async def handle_inbound(msg: InboundMsg) -> None:
    """Main entry point for inbound messages. Scheduled on the main event loop (long-connection threads submit via run_coroutine_threadsafe).

    All exceptions are swallowed and logged — one message's failure must not take down the long connection / process.
    """
    from integrations.channels.relay_dispatch import dispatch_to_desktop
    if await dispatch_to_desktop(msg, SessionLocal):
        return
    if inbound_sessions.already_handled(f"{msg.channel_id}:{msg.message_id}" if msg.message_id else ""):
        return
    if not (msg.text or "").strip() and not msg.attachments:
        return
    # A desktop's deliveries carry their own receipt (desktop_worker).
    if msg.message_id and current_relay_adapter() is None:
        try:
            if not await run_in_session(inbound_sessions.claim_message, msg.channel_id, msg.message_id):
                return
        except Exception:  # noqa: BLE001 - better answered twice than not at all
            logger.warning("[channels] 消息去重登记失败 channel_id=%s", msg.channel_id, exc_info=True)
    # Per-conversation serialization: until an in-progress run finishes, later messages in the same conversation queue up, avoiding history races/corruption.
    async with inbound_state.conv_locks[inbound_sessions.conv_key(msg)]:
        await process_inbound(msg)


def _inbound_target(db, channel_id: str) -> Optional[ChannelConnection]:
    return ChannelConnectionRepository(db).get_enabled_detached(channel_id)


def _set_relay_error(message: str) -> None:
    relay = current_relay_adapter()
    if relay:
        relay.error = message


async def _notify_failure(adapter, conn, msg: InboundMsg, placeholder_id, notice: str) -> None:
    try:
        await inbound_delivery.replace_placeholder(
            adapter, conn, msg, placeholder_id, f"⚠️ {notice}"
        )
    except Exception:  # noqa: BLE001
        logger.debug("[channels] 失败消息回推异常", exc_info=True)


def _observe(db, channel_id: str, msg: InboundMsg) -> None:
    repo = ChannelConnectionRepository(db)
    conn = repo.get_by_id(channel_id)
    inbound_observation.observe_message(db, conn, msg)
    repo.touch_event(conn.channel_id)  # bystander traffic still proves the connection is alive


def _reset(db, channel_id: str, msg: InboundMsg) -> None:
    conn = ChannelConnectionRepository(db).get_by_id(channel_id)
    inbound_sessions.reset_session(db, conn, msg)


def _session_for(db, channel_id: str, msg: InboundMsg) -> str:
    conn = ChannelConnectionRepository(db).get_by_id(channel_id)
    return inbound_sessions.find_or_create_session(db, conn, msg).chat_id


def _drain_observed(db, chat_id: str):
    from core.db.models import ChatSession

    return inbound_observation.drain_observed(db, db.get(ChatSession, chat_id))


def _admit_run(db, msg: InboundMsg, chat_id: str, user_text: str, uploaded_files):
    """Build the run context and accept the run; returns everything the launch needs, detached."""
    from core.chat.context import build_runtime_context, collect_historical_attachments
    from core.chat.sequencer import ChatSequencer
    from core.ontology.runtime_policy import build_user_ontology_runtime

    repo = ChannelConnectionRepository(db)
    conn = repo.get_by_id(msg.channel_id)
    owner_id = conn.owner_user_id
    enabled = inbound_sessions.resolve_enabled(db, conn, owner_id)
    # Enable thinking: same as the web client's default in non-fast mode. With thinking off,
    # models (Qwen family especially) tend to emit shallow filler like "I'll get right on X"
    # without actually landing on tool calls, idling repeatedly across turns. Thinking never
    # leaks into the channel reply: it arrives as separate thinking events, which
    # collect_reply ignores (it only accumulates content/meta).
    context = build_runtime_context(
        model_name=None, user_id=owner_id, chat_id=chat_id, enable_thinking=True,
        uploaded_files=uploaded_files,
        enabled_skills=enabled["enabled_skills"], enabled_agents=enabled["enabled_agents"],
        enabled_mcps=enabled["enabled_mcps"], enabled_kbs=enabled["enabled_kbs"],
    )
    ontology_enabled, ontology_runtime = build_user_ontology_runtime(
        user_id=owner_id,
        task=user_text,
        db=db,
    )
    context["ontology_enabled"] = ontology_enabled
    context["ontology_runtime"] = ontology_runtime
    # Cross-turn file readability: inject files uploaded/generated earlier in this session
    # (including last turn's Feishu attachments) as a summary block so the model gets real
    # file_ids to call read_artifact with. Exclude this turn's attachments (already injected
    # in full via uploaded_files) to avoid duplication. build_runtime_context doesn't include
    # this field, so we add it here (aligned with the web client's historical_files injection
    # in chats.py).
    current_file_ids = {f.get("file_id") for f in uploaded_files if f.get("file_id")}
    context["historical_files"] = collect_historical_attachments(
        chat_id, owner_id, exclude_file_ids=current_file_ids,
    )
    # Bind to a specific sub-agent: pin the whole run to that sub-agent (running with its own
    # prompt/tools/model/knowledge bases), via the workflow's direct sub-agent mode. NULL →
    # unset, run with the owner's default capabilities (main agent).
    # Note: the sub-agent carries its own capability bindings, which override the whitelist
    # narrowing from resolve_enabled above — this is intended behavior.
    direct_agent_id = conn.agent_id or (conn.config or {}).get("desktop_relay_agent_id")
    if direct_agent_id:
        context["agent_id"] = direct_agent_id
    # Let the agent self-create scheduled delivery tasks within this conversation
    context["channel_origin"] = {
        "channel_id": conn.channel_id,
        "conversation_id": msg.external_conversation_id,
        "chat_type": msg.chat_type,
        # channel_type lets the agent be told *which* platform it is in, so it can reach
        # for that platform's CLI to pull group history the bot never received (anything
        # from before it joined). Delivery targets never needed it; the prompt does.
        "channel_type": conn.channel_type,
    }
    accepted = ChatSequencer(db).accept_main_run(
        chat_id=chat_id,
        user_id=owner_id,
        user_content=user_text,
        user_extra_data={
            "channel_sender_open_id": msg.sender_id,
            "channel_sender_name": msg.sender_name,
            "channel_message_id": msg.message_id,
            "channel_attachments": [f.get("file_id") for f in uploaded_files],
            "attachments": [
                {"file_id": f.get("file_id"), "name": f.get("name")} for f in uploaded_files
            ],
        },
        request_payload={
            "channel_id": msg.channel_id,
            "source": "desktop_channel" if (conn.config or {}).get("desktop_relay") else "channel",
            "kind": "chat",
        },
    )
    run_id = accepted.run.run_id
    try:
        session_messages = inbound_sessions.load_history(db, chat_id, owner_id)
        repo.touch_event(conn.channel_id)
        # The commits above expire the rows' columns; refresh before detaching so the
        # launch reads them without a session.
        db.refresh(accepted.run)
        db.expunge(accepted.run)
    except Exception:
        db.rollback()
        ChatSequencer(db).abandon_pending_run(run_id, reason="channel preparation failed")
        raise
    return accepted.run, context, session_messages


def _abandon(db, run_id: str, reason: str) -> None:
    from core.chat.sequencer import ChatSequencer

    ChatSequencer(db).abandon_pending_run(run_id, reason=reason)


async def process_inbound(msg: InboundMsg) -> None:
    try:
        conn = await run_in_session(_inbound_target, msg.channel_id)
        if conn is None:
            logger.warning("[channels] inbound 无对应启用连接 channel_id=%s", msg.channel_id)
            return

        adapter = get_adapter(conn.channel_type)

        # Group listening gate. Only reached at all when the platform actually delivers non-@
        # group messages (needs the channel app's "read all group messages" permission);
        # otherwise every inbound group message is an @ and this is a no-op.
        if msg.chat_type == "group" and not await inbound_observation.resolve_addressed(adapter, conn, msg):
            if conn.group_listen_mode == "observe_all":
                await run_in_session(_observe, conn.channel_id, msg)
                logger.info(
                    "[channels] 旁听群消息 channel_id=%s type=%s conv=%s",
                    conn.channel_id, conn.channel_type, msg.external_conversation_id,
                )
            else:
                # mention_only → drop entirely, exactly as before this feature existed.
                # Logged because reaching this line at all is the *only* evidence that the
                # platform is delivering non-@ group messages (i.e. that the "read all group
                # messages" permission is actually granted). Without it, "the bot ignores the
                # group" and "the platform never sends the group" look identical from outside.
                # DEBUG, not INFO: an active group would otherwise flood the log.
                logger.debug(
                    "[channels] 丢弃未 @ 的群消息（旁听未开启）channel_id=%s type=%s",
                    conn.channel_id, conn.channel_type,
                )
            # Either way: no reset-command handling, no run, no placeholder, no reply.
            return

        admit = await run_in_session(module_route, conn)
        if admit is not None:
            await admit(conn, msg, adapter)
            return

        # Channel-side "new conversation / clear context": soft-deleting the current session is
        # enough (the next message automatically creates an empty session); no agent run. This is
        # where /new and clear-context actually take effect in Feishu and other clients —
        # otherwise the command would be fed to the agent as plain text and the history would keep
        # being reused, impossible to clear.
        if inbound_sessions.is_reset_command(msg.text):
            await run_in_session(_reset, conn.channel_id, msg)
            try:
                await adapter.send_text(conn, msg, "✅ 已开启新对话，之前的上下文已清除。")
            except Exception:  # noqa: BLE001
                logger.debug("[channels] 清空回执发送失败", exc_info=True)
            return

        chat_id = await run_in_session(_session_for, conn.channel_id, msg)

    except Exception:
        logger.exception("[channels] inbound 准备阶段失败 channel_id=%s", msg.channel_id)
        _set_relay_error("本机机器人准备失败")
        return

    # The placeholder goes out while the turn is prepared (attachments, group history, admission):
    # neither waits for the other. Whatever the user sees next awaits it first, so nothing overtakes it.
    async with asyncio.TaskGroup() as group:
        placeholder = group.create_task(_send_placeholder(adapter, conn, msg))
        await _answer(conn, adapter, msg, chat_id, placeholder)


def _is_busy(db, chat_id: str) -> bool:
    from core.chat.sequencer import ChatSequencer

    return ChatSequencer(db).get_active_run(chat_id) is not None


async def _admit_in_turn(msg: InboundMsg, chat_id: str, user_text: str, uploaded_files):
    """Accept the run once the conversation is free.

    ``conv_locks`` queues messages of this process only; another process (or the web page) may be
    answering in the same conversation."""
    from core.chat.sequencer import ChatBusyError

    deadline = time.monotonic() + BUSY_WAIT_S
    while True:
        try:
            return await run_in_session(_admit_run, msg, chat_id, user_text, uploaded_files)
        except ChatBusyError:
            if time.monotonic() >= deadline:
                raise
        await asyncio.sleep(BUSY_POLL_S)
        while time.monotonic() < deadline and await run_in_session(_is_busy, chat_id):
            await asyncio.sleep(BUSY_POLL_S)


async def _send_placeholder(adapter, conn, msg: InboundMsg) -> Optional[str]:
    """Tell the user the message is being worked on; the id of that line when it can be replaced.

    Prefer the channel's send_placeholder (DingTalk: robot API, recallable) — only that
    path yields a message_id supporting the later edit/recall-replace; otherwise plain
    send_text."""
    try:
        send = getattr(adapter, "send_placeholder", None) or adapter.send_text
        sent = await send(conn, msg, "🤔 正在处理，请稍候…")
        return sent.message_id if sent.success else None
    except Exception:  # noqa: BLE001
        logger.debug("[channels] 占位消息发送失败", exc_info=True)
        return None


async def _answer(conn, adapter, msg: InboundMsg, chat_id: str, placeholder: asyncio.Task) -> None:
    """Prepare the turn, run it and deliver its reply. Every way out replaces the placeholder."""
    owner_id = conn.owner_user_id
    try:
        uploaded_files = await inbound_attachments.ingest_attachments(adapter, conn, owner_id, chat_id, msg)
        if (msg.text or "").strip():
            user_text = msg.text
        elif uploaded_files:
            user_text = "[收到文件] " + "、".join(f.get("name", "") for f in uploaded_files)
        else:
            await _notify_failure(adapter, conn, msg, await placeholder,
                                  "文件没有收到（下载失败或超过大小上限），请重新发送。")
            return
        # Label the speaker in group scenarios so the agent can tell multi-person conversations apart
        if msg.chat_type == "group":
            user_text = f"{inbound_observation.speaker_label(msg)}：{user_text}"
            # Deterministic incremental pull, before draining: whatever the platform pushed
            # (possibly nothing) plus whatever we can pull ends up in the same buffer, and the
            # drain below sees both. Failure is absorbed inside — it must not block the reply.
            await inbound_history.pull_history(adapter, conn, msg, chat_id)
            # observe_all: prepend everything the group said since the last @ as background.
            # Prepending into user_text (rather than a separate context field) means it is
            # persisted with the turn, so later turns still see the group log through normal
            # history loading and compaction — no second retention mechanism to maintain.
            observed = await run_in_session(_drain_observed, chat_id)
            if observed:
                user_text = inbound_observation.render_observed_block(observed) + user_text

        accepted_run, context, session_messages = await _admit_in_turn(
            msg, chat_id, user_text, uploaded_files
        )
    except Exception:
        logger.exception("[channels] inbound 准备阶段失败 channel_id=%s", msg.channel_id)
        _set_relay_error("本机机器人准备失败")
        await _notify_failure(adapter, conn, msg, await placeholder, "处理出错了，请稍后重试。")
        return

    # Channel adaptation: IM clients like Feishu have no approval UI for MySpace write
    # operations. Without pre-authorization, the gate would suspend on a MySpace write waiting
    # for out-of-band user confirmation (collect_reply only recognizes content/meta;
    # file_confirm is dropped) → stuck until the 2h timeout with the placeholder never updated.
    # The bot runs as the owner, and in private chat the message sender is the owner themselves,
    # so pre-mark this session as allowed — equivalent to the owner approving their own write.
    # (Sub-agents remain non-interactive; their /myspace writes are still rejected.)
    try:
        from core.llm.tools import confirmation as _mc
        if not (conn.config or {}).get("desktop_relay"):
            _mc.allow_session(chat_id)
    except Exception:  # noqa: BLE001 — a pre-authorization failure must not take down the whole run
        logger.debug("[channels] myspace 写预授权失败 chat_id=%s", chat_id, exc_info=True)

    try:
        run = await admission.start_run(
            accepted_run=accepted_run,
            chat_id=chat_id,
            user_id=owner_id,
            session_messages=session_messages,
            effective_user_message=user_text,
            raw_user_message=user_text,
            context=context,
            model_name=None,
        )
    except Exception as exc:
        await run_in_session(_abandon, accepted_run.run_id, str(exc))
        logger.exception("[channels] inbound run 启动失败 channel_id=%s", msg.channel_id)
        _set_relay_error("本机机器人启动失败")
        await _notify_failure(adapter, conn, msg, await placeholder, "处理出错了，请稍后重试。")
        return

    try:
        relay_adapter = current_relay_adapter()
        if relay_adapter:
            relay_adapter.record_run(run.run_id, owner_id)
        reply, gen_artifacts = await inbound_delivery.collect_reply(run.run_id)
    except Exception as exc:
        logger.exception("[channels] inbound run 失败 channel_id=%s", msg.channel_id)
        _set_relay_error("本机机器人执行失败")
        detail = str(exc).strip() if isinstance(exc, inbound_delivery.ChannelRunError) else ""
        await _notify_failure(
            adapter, conn, msg, await placeholder, detail or "处理出错了，请稍后重试。"
        )
        return

    # The assistant reply is **not persisted here**: start_run's background executor already
    # saves it with usage/model/tool_calls/artifacts when the stream ends. Saving it again would
    # create a duplicate message without usage (tokens recorded as 0).
    try:
        if reply:
            await inbound_delivery.deliver_reply(adapter, conn, msg, reply, await placeholder)
        else:
            note = "已为你生成文件。" if gen_artifacts else "（本次无文本回复）"
            await inbound_delivery.replace_placeholder(adapter, conn, msg, await placeholder, note)
        if getattr(adapter, "push_file", None):
            for content, name, mime in await run_db(
                inbound_attachments.load_generated_files, gen_artifacts
            ):
                fr = await adapter.push_file(conn, msg, content, name, mime)
                if not fr.success:
                    logger.warning("[channels] 文件回传失败 name=%s kind=%s", name, fr.error_kind)
    except Exception:
        logger.exception("[channels] inbound 回推阶段失败 channel_id=%s", msg.channel_id)
        _set_relay_error("本机机器人回复回传失败")

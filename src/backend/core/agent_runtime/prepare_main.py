"""Assemble the main agent and its complete contextual input."""

from __future__ import annotations

import asyncio
import logging
import time as _time

import core.agent_runtime.budget as budget
import core.agent_runtime.intent_routing as intent_routing
import core.agent_runtime.skills as skills
import core.agent_runtime.targets as targets
import core.capabilities.catalog.resolver as catalog_resolver
import core.llm.factory as factory
from core.agent_runtime import turn_resources
from core.agent_runtime._turn_common import (
    init_stream_tracking,
    inject_turn_session_blocks,
    shared_executor_kwargs,
)
from core.agent_runtime.main_state import MainTurn
from core.db.threads import run_db, run_in_session
from core.llm.citations import allocator
from core.llm.constants import KIND_REMINDER, POLICY_NEVER, SESSION_CONTEXT_META_KEY
from core.llm.context import items
from core.llm.factory.prompts.scheduled_task import is_scheduled_task_turn
from core.llm.factory.turn_inputs import TurnInputs
from core.llm.runtime import streaming

logger = logging.getLogger(__name__)


def _load_subagent_visibility(db, user_id: str, *, evaluation: bool):
    """The user's own sub-agents and the built-in ones they switched off."""
    from core.capabilities.agents.edition import UserAgentService
    from core.auth.users import UserService

    visible = [] if evaluation else UserAgentService(db).list_for_user(user_id)
    return visible, UserService(db).get_disabled_builtin_subagent_ids(user_id)


async def _subagent_visibility(user_id: str, *, evaluation: bool):
    try:
        return await run_in_session(_load_subagent_visibility, user_id, evaluation=evaluation)
    except Exception as _exc:
        logger.warning("[workflow] failed to load visible subagents: %s", _exc)
        return [], set()


async def _assemble(
    turn: MainTurn, base_visible_subagents: list, plan_chat: bool, inputs: TurnInputs
) -> None:
    """Build the main agent for the mode the context resolves to right now.

    ``inputs`` is the turn's: a rebuild for another mode reuses what the first
    build loaded.
    """
    # 极速模式：配置化检索工具集 + 独立 turbo 提示词 + 迭代硬上限。
    # plan 会话有自己的编排语义，不进入极速裁剪。
    _stream_mode_spec = await run_db(targets._resolve_mode_spec, turn.context)
    _turbo_chat = _stream_mode_spec is not None and _stream_mode_spec.restricted and not plan_chat
    turn.visible_subagents = list(base_visible_subagents)
    if _turbo_chat:
        # 收窄模式下子智能体不再只靠手动呼唤入场：模式自己圈定的那批常驻，
        # 本轮被 @/显式委派命中的那个并上去（系统提示词也就只渲染这几行）。
        # 模式没圈人时退回原契约——只有被呼唤的那个能进。
        turn.visible_subagents = targets._mode_visible_subagents(
            _stream_mode_spec, turn.visible_subagents, turn.mentioned_ids
        )
    explicit_skill_ids = skills._explicit_skill_ids_from_context(turn.context)
    explicit_mcp_ids = [m for m in (turn.context.get("mcp_ids") or []) if isinstance(m, str)]
    turn.agent, turn.mcp_clients = await factory.create_agent_executor(
        **shared_executor_kwargs(turn),
        # The question this turn answers; skill-appendix providers match cases against it.
        user_query=getattr(turn, "user_message", None),
        # A module's dedicated agent (core.harness.registry.AgentProfile) can run
        # as a normal ChatRun: the run's context names it and it survives launch,
        # steer, handoff and recovery snapshots with the rest of the context.
        profile=str(turn.context.get("profile") or "") or None,
        profile_ref=str(turn.context.get("profile_ref") or "") or None,
        enabled_skill_ids=catalog_resolver.enabled_skill_ids_from_context(turn.context),
        enabled_mcp_ids=catalog_resolver.enabled_mcp_ids_from_context(turn.context),
        enabled_kb_ids=catalog_resolver.enabled_kb_ids_from_context(turn.context),
        turbo_mode=_turbo_chat,
        mode_spec=_stream_mode_spec,
        # 仅 turbo 模式消费；能力说明仍走 user message 注入，不进全量清单。
        turbo_explicit_skill_ids=explicit_skill_ids if _turbo_chat else None,
        turbo_explicit_mcp_ids=explicit_mcp_ids if _turbo_chat else None,
        # 渐进式插件加载：本轮显式呼唤的能力不得被延迟（用户消息注入已承诺
        # 其可用），并作为会话级激活落库。
        invoked_skill_ids=explicit_skill_ids,
        invoked_mcp_ids=explicit_mcp_ids,
        required_mcp_ids=(
            [str(turn.context["connector_id"])] if turn.context.get("connector_id") else None
        ),
        visible_subagents=turn.visible_subagents or None,
        plan_mode=plan_chat,
        workflow_mode=bool(turn.context.get("workflow_chat", False)),
        scheduled_task_turn=is_scheduled_task_turn(turn.context),
        # The single source of truth for update_plan: channels and automation
        # have no plan bar, and plan_chat must not nest plan tracking.
        top_level_chat=(
            bool(turn.context.get("chat_id"))
            and not turn.context.get("channel_origin")
            and not turn.context.get("automation_run")
            and not plan_chat
        ),
        turn_inputs=inputs,
    )


async def _inject_explicit_skill_hint(turn: MainTurn) -> None:
    """Tell the model which capabilities the user selected for this turn.

    Built after assembly: a desktop run fetches a selected cloud skill (or
    freezes a switched-off one the user picked) while the agent is assembled,
    so only the run's frozen loader knows its directory. The global loader is
    tried first so a skill it lists keeps its published path.
    """
    from core.capabilities.skills.loader_factory import get_skill_loader

    loaders = [get_skill_loader()]
    prepared = getattr(turn.agent, "_jx_prepared_capabilities", None)
    if prepared is not None:
        try:
            loaders.append(await asyncio.to_thread(prepared.skill_loader))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[skill_inject] run skill loader unavailable: %s", exc)
    skill_msg = await asyncio.to_thread(skills._build_skill_injection, turn.context, loaders=loaders)
    if skill_msg and turn.session_messages:
        turn.session_messages.insert(-1, skill_msg)
        logger.info(
            "[skill_inject] injected skill instructions for '%s'",
            turn.context.get("skill_id"),
        )


async def prepare_main(turn: MainTurn, inputs: TurnInputs):
    """Assemble the main agent; ``inputs`` is the turn's, shared by every assembly."""
    _wf_start = _time.monotonic()

    yield {"type": "thinking", "message": "正在分析您的问题..."}
    for ontology_event in turn.ontology_runtime.get("runtime_events", []):
        yield dict(ontology_event)
    turn.ontology_event_cursor = len(turn.ontology_runtime.get("runtime_events", []))

    _stream_user_id = str(turn.context.get("user_id", ""))
    _stream_model_name = str(turn.context.get("model_name", ""))
    _explicit_command = turn.context.get("explicit_subagent_command")
    _explicit_agent_id = (
        str(_explicit_command.get("agent_id"))
        if isinstance(_explicit_command, dict) and _explicit_command.get("agent_id")
        else ""
    )
    _mention_agent_id = str(turn.context.get("mention_agent_id") or "")
    # Intent routing (mode_slug=auto) opens before assembly so the agent is
    # built for a real mode; its planning read is independent of the sub-agent
    # read, so both run side by side ahead of the first token.
    (_user_agents, _disabled_builtin_ids), _route = await asyncio.gather(
        _subagent_visibility(
            _stream_user_id, evaluation=bool(turn.context.get("evaluation_session"))
        ),
        intent_routing.start(turn),
    )

    turn.visible_subagents = targets._runtime_visible_subagents(
        _user_agents,
        {
            "enabled_skill_ids": catalog_resolver.enabled_skill_ids_from_context(turn.context) or [],
            "enabled_mcp_ids": catalog_resolver.enabled_mcp_ids_from_context(turn.context) or [],
            "enabled_kb_ids": catalog_resolver.enabled_kb_ids_from_context(turn.context) or [],
        },
        _disabled_builtin_ids,
        [_explicit_agent_id, _mention_agent_id],
    )
    # Prefer the structured per-turn target. Text parsing remains a
    # compatibility fallback for callers that only include @name.
    _delegated_agent_id = _explicit_agent_id or _mention_agent_id
    if _delegated_agent_id and any(
        str(item.get("agent_id") or "") == _delegated_agent_id for item in turn.visible_subagents
    ):
        turn.mentioned_ids = [_delegated_agent_id]
    else:
        turn.mentioned_ids = targets._parse_agent_mentions(
            turn.user_message, turn.visible_subagents
        )

    _plan_chat = bool(turn.context.get("plan_chat", False))
    # 智能路由（mode_slug=auto）：识别开始就发卡片；先按当前模式（首轮按回退模式）装配，
    # 识别请求复用这个 agent 的前缀，结论要换模式时才重新装配（见 intent_routing）。
    if _route is not None:
        yield intent_routing.call_event(_route)
        if _route.settled:
            yield intent_routing.result_event(_route)
    _base_visible_subagents = turn.visible_subagents
    await _assemble(turn, _base_visible_subagents, _plan_chat, inputs)

    logger.info("[workflow] agent created in %.0fms", (_time.monotonic() - _wf_start) * 1000)

    # 证据锚点：把发号器绑到 agent 上（中间件与本函数由此共享同一个计数器；
    # 仅靠 ContextVar 不行——本函数是 async generator，与 agent 执行所在的
    # task 上下文不互通）
    allocator.attach_allocator(turn.agent, turn.anchor_allocator)

    await _inject_explicit_skill_hint(turn)

    # The per-turn sub-agent constraint goes into the current user message.
    # Keeps it OUT of the system prompt so the LLM provider's prefix cache
    # hits across turns within a chat (otherwise every turn with different
    # targets would re-build the cache from scratch). A strict natural-
    # language command remains on this normal model stream; it only
    # constrains the model's next real tool call instead of fabricating one
    # in the workflow layer.
    if turn.mentioned_ids and turn.visible_subagents:
        from core.llm.subagents.tool import build_explicit_subagent_command_hint, build_subagent_mention_hint

        if _delegated_agent_id:
            _mention_hint = build_explicit_subagent_command_hint(
                turn.visible_subagents, _delegated_agent_id
            )
        else:
            _mention_hint = build_subagent_mention_hint(turn.visible_subagents, turn.mentioned_ids)
        if (
            _mention_hint
            and turn.session_messages
            and turn.session_messages[-1].get("role") in ("user", "human")
        ):
            mention_item = items.make_text_context_item(
                _mention_hint,
                item_id="harness:subagent_routing",
                kind=KIND_REMINDER,
                origin="harness:subagent_routing",
                trust="system",
                created_seq=0,
                priority=950,
                token_budget=4_000,
                truncation_policy=POLICY_NEVER,
            )
            turn.session_messages.insert(
                -1,
                {
                    "role": "user",
                    "content": _mention_hint,
                    SESSION_CONTEXT_META_KEY: items.session_context_metadata(
                        mention_item
                    ),
                },
            )

    # Pre-turn compaction safety net: when end-of-turn background compaction
    # failed or was skipped, or the previous turn's tool calls blew up the
    # history, compact once synchronously. Below the threshold this is a pure
    # byte estimate (no DB, no LLM). Must run **before** the frozen memory block
    # injection: identity/memory blocks are re-injected every turn and must not
    # be baked into the persistent checkpoint.
    # The window comes from the model object, which saves a DB query; an
    # unconfigured one raises rather than running with the wrong window.
    _actual_model, turn.ctx_window = budget._resolve_agent_model_runtime(
        turn.agent, _stream_model_name
    )
    try:
        from core.chat.compaction.service import maybe_run_pre_turn_compaction
        from core.llm.context.parent_background import split_parent_background

        # A side chat's parent background is re-read every turn, like the session
        # blocks below: compact only the side chat's own history, then put it back.
        _parent_background, _own_history = split_parent_background(turn.session_messages)
        turn.session_messages, _ = await maybe_run_pre_turn_compaction(
            turn.context.get("chat_id"),
            _own_history,
            run_id=str(turn.context.get("run_id") or ""),
            **budget._pre_turn_compaction_inputs(turn.agent, turn.ctx_window, _actual_model),
        )
        if _parent_background is not None:
            turn.session_messages = [_parent_background, *turn.session_messages]
    except Exception as _pt_exc:  # noqa: BLE001
        from core.harness.hooks import HookPaused

        if isinstance(_pt_exc, HookPaused):
            raise
        logger.warning("[workflow] pre-turn compaction failed: %s", _pt_exc)

    await inject_turn_session_blocks(
        turn, skip_identity=bool(turn.context.get("evaluation_session"))
    )

    if _route is not None:
        _provisional = _route.provisional_slug
        _routed = await intent_routing.decide(turn, _route)
        if not _route.settled:
            yield intent_routing.result_event(_route)
        if _routed != _provisional:
            # 换模式：丢掉按当前模式装好的 agent，按新模式重装。历史、压缩与会话块不变。
            # 旧连接并发关闭，最多等宽限期：池化 STDIO 只是归还租约，宽限期内就完成，
            # 重装时原样复用；慢的 HTTP 断开转到后台，不拖首字。
            stale_clients, turn.mcp_clients = turn.mcp_clients, []
            await turn_resources.close_clients_within_grace(stale_clients)
            await _assemble(turn, _base_visible_subagents, _plan_chat, inputs)
            allocator.attach_allocator(turn.agent, turn.anchor_allocator)
            _actual_model, turn.ctx_window = budget._resolve_agent_model_runtime(
                turn.agent, _stream_model_name
            )

    turn.streaming_agent = streaming.StreamingAgent(turn.agent, turn.mcp_clients)
    init_stream_tracking(turn)

"""Build the main agent, and compact the history it starts from."""

from __future__ import annotations

import logging

import core.agent.turn.preparation.budget as budget
import core.agent.turn.preparation.skills as skills
import core.agent.turn.preparation.subagents as subagents
import core.agent.turn.preparation.targets as targets
from core.agent.assembly.prompts.scheduled_task import is_scheduled_task_turn
from core.agent.context.additions.parent_background import split_parent_background
from core.agent.turn.preparation.turn_agent import assemble_agent, turn_request
from core.agent.turn.state import MainTurn
from core.chat.compaction import service as compaction_service
from core.foundation.db.threads import run_db
from core.foundation.harness.hooks import HookPaused

logger = logging.getLogger(__name__)


async def assemble_main_agent(turn: MainTurn) -> None:
    """Build the main agent for the mode the context resolves to right now.

    A rebuild for another mode reuses what the first build loaded (``turn.inputs``).
    """
    context = turn.context
    plan_chat = bool(context.get("plan_chat", False))
    # 极速模式：配置化检索工具集 + 独立 turbo 提示词 + 迭代硬上限。
    # plan 会话有自己的编排语义，不进入极速裁剪。
    mode_spec = await run_db(targets.resolve_mode_spec, context)
    turbo = mode_spec is not None and mode_spec.restricted and not plan_chat
    turn.visible_subagents = (
        # 收窄模式下子智能体不再只靠手动呼唤入场：模式自己圈定的那批常驻，
        # 本轮被 @/显式委派命中的那个并上去（系统提示词也就只渲染这几行）。
        subagents.of_mode(mode_spec, turn.available_subagents, turn.mentioned_ids)
        if turbo
        else list(turn.available_subagents)
    )
    invoked_skill_ids = skills.explicit_skill_ids_from_context(context)
    invoked_mcp_ids = [m for m in (context.get("mcp_ids") or []) if isinstance(m, str)]
    enabled = targets.enabled_capability_ids(context, absent=None)
    request = turn_request(
        turn,
        **enabled,
        user_query=turn.user_message,
        # A module's dedicated agent can run as a normal ChatRun: the run's context names it
        # and it survives launch, steer, handoff and recovery snapshots with the rest.
        profile=str(context.get("profile") or "") or None,
        profile_ref=str(context.get("profile_ref") or "") or None,
        turbo_mode=turbo,
        mode_spec=mode_spec,
        # 仅 turbo 模式消费；能力说明仍走 user message 注入，不进全量清单。
        turbo_explicit_skill_ids=invoked_skill_ids if turbo else None,
        turbo_explicit_mcp_ids=invoked_mcp_ids if turbo else None,
        # 渐进式插件加载：本轮显式呼唤的能力不得被延迟（用户消息注入已承诺
        # 其可用），并作为会话级激活落库。
        invoked_skill_ids=invoked_skill_ids,
        invoked_mcp_ids=invoked_mcp_ids,
        required_mcp_ids=[str(context["connector_id"])] if context.get("connector_id") else None,
        visible_subagents=turn.visible_subagents or None,
        plan_mode=plan_chat,
        workflow_mode=bool(context.get("workflow_chat", False)),
        scheduled_task_turn=is_scheduled_task_turn(context),
        # The single source of truth for update_plan: channels and automation
        # have no plan bar, and plan_chat must not nest plan tracking.
        top_level_chat=(
            bool(context.get("chat_id"))
            and not context.get("channel_origin")
            and not context.get("automation_run")
            and not plan_chat
        ),
    )
    await assemble_agent(turn, request)


async def compact_history(turn: MainTurn) -> None:
    """Pre-turn compaction safety net.

    When end-of-turn background compaction failed or was skipped, or the
    previous turn's tool calls blew up the history, compact once synchronously.
    Below the threshold this is a pure byte estimate (no DB, no LLM).
    """
    try:
        # A side chat's parent background is re-read every turn, like the session
        # blocks: compact only the side chat's own history, then put it back.
        parent_background, own_history = split_parent_background(turn.session_messages)
        turn.session_messages, _ = await compaction_service.maybe_run_pre_turn_compaction(
            turn.context.get("chat_id"),
            own_history,
            run_id=str(turn.context.get("run_id") or ""),
            **budget.pre_turn_compaction_inputs(turn.agent, turn.ctx_window, turn.model_name),
        )
        if parent_background is not None:
            turn.session_messages = [parent_background, *turn.session_messages]
    except HookPaused:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("[workflow] pre-turn compaction failed: %s", exc)

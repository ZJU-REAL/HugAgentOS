"""Resume eligible autonomous Loops after process restart."""

from __future__ import annotations

import asyncio
import os

import orchestration.loops.admission as _orchestration_loops_admission
from core.foundation.db.threads import run_in_session
from core.foundation.infra.concurrency.background import spawn
from core.foundation.infra.logging import get_logger
from core.foundation.infra.time import utc_now
from core.runs import constants as run_constants
from sqlalchemy import exists

logger = get_logger(__name__)


def _mark_interrupted(db, loop_ids) -> None:
    from features.automation.loops import LoopService

    for loop_id in loop_ids:
        LoopService(db).mark_interrupted(
            loop_id, reason="服务重启导致运行中断，可点击「继续」从断点续跑"
        )


async def resume_running_loops() -> int:
    """启动对账 + 按需自动续跑：进程重启后收养/归位孤儿自主循环。

    换主进程时也会执行，此时另一个进程里的循环可能还在跑，所以只处理运行租约已失效的
    循环。刚退出的进程留下的租约要等到期才看得出来，因此租约仍有效时到期后再查一次。
    """
    resumed, still_leased = await _settle_orphans()
    if still_leased:
        spawn(_settle_later(), name="loop_recovery_recheck")
    return resumed


async def _settle_later() -> None:
    await asyncio.sleep(run_constants.RUN_LEASE_SECONDS + 5)
    await _settle_orphans()


async def _settle_orphans() -> tuple[int, int]:
    """归位没有有效运行租约的 running 循环，返回 (已续跑数, 仍持有租约的循环数)。

    对每一个孤儿：

    - ``LOOP_AUTO_RESUME=true`` → 用**持久化的启动参数**（agent_loops.extra_data.
      start_params：模型/评审模型/轮数/思考档位）原样续跑——账本在 DB 有镜像、
      沙箱有 feature_list.json，driver 自动断点续跑，不再悄悄降级到默认模型。
    - 关闭（默认）→ 状态归位为 ``interrupted``（可续跑），不再留下永远 running 的
      僵尸行（历史坑：僵尸 running 行既误导列表页、又让 cancel 无处下手）。

    'awaiting_human'/终态一律不动。
    """
    from core.foundation.db.models import AgentLoop, ChatRun

    auto = os.getenv("LOOP_AUTO_RESUME", "false").strip().lower() in ("1", "true", "yes")
    resumed = 0

    def _running_loop_specs(db):
        leased = exists().where(
            ChatRun.chat_id == AgentLoop.chat_id,
            ChatRun.status.in_(run_constants.LIVE_STATUSES),
            ChatRun.lease_expires_at > utc_now(),
        )
        running = db.query(AgentLoop).filter(AgentLoop.status == "running")
        loops = running.filter(~leased).all()
        return running.filter(leased).count(), [
            (
                x.loop_id,
                x.chat_id,
                x.user_id,
                dict(x.goal_spec or {}),
                dict(x.budget or {}),
                (x.extra_data or {}).get("project_id"),
                dict((x.extra_data or {}).get("start_params") or {}),
            )
            for x in loops
        ]

    still_leased, specs = await run_in_session(_running_loop_specs)

    if not auto:
        if specs:
            await run_in_session(_mark_interrupted, [spec[0] for spec in specs])
            logger.info("[startup] orphan loops marked interrupted: %d", len(specs))
        return 0, still_leased

    for loop_id, chat_id, user_id, goal_spec, budget, project_id, params in specs:
        if not chat_id:
            continue
        try:
            await _orchestration_loops_admission.start_autonomous_loop_run(
                loop_id=loop_id,
                chat_id=chat_id,
                user_id=user_id,
                goal_spec=goal_spec,
                budget=budget,
                model_name=params.get("model_name"),
                model_provider_id=params.get("model_provider_id"),
                evaluator_model=params.get("evaluator_model"),
                worker_max_iters=int(params.get("worker_max_iters") or 15),
                hitl_enabled=bool(params.get("hitl_enabled")),
                enable_thinking=bool(params.get("enable_thinking")),
                chat_mode=params.get("chat_mode"),
                project_id=project_id,
                automation_run=bool(params.get("automation_run")),
                is_resume=True,
            )
            resumed += 1
            logger.info("autonomous_loop_resumed", loop_id=loop_id)
        except Exception:  # noqa: BLE001
            logger.warning("autonomous_loop_resume_failed loop_id=%s", loop_id, exc_info=True)
    return resumed, still_leased

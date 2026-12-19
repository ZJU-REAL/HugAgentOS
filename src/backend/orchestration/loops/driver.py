"""Autonomous Loop driver — run-level self-driving loop with requirement ledger, reviewer, and git checkpoints."""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from core.db.threads import run_db
from core.infra.logging import get_logger
from orchestration.loops.constants import CONTINUE, DONE, NEED_HUMAN
from orchestration.loops.planner import plan_requirements, replan_remaining, scout_workspace
from orchestration.loops.requirements import GoalSpec, decompose_requirements, extract_acceptance_criteria
from orchestration.loops.reviewer import loop_tool_result_limit, review_requirement

logger = get_logger(__name__)

EmitFn = Callable[[Dict[str, Any]], Awaitable[None]]
CancelFn = Callable[[], bool]
SteeringFn = Callable[[], List[str]]

_STREAM_CANCEL_POLL_SEC = 0.25
_WORKSPACE = "/workspace"
_LEDGER_PATH = f"{_WORKSPACE}/feature_list.json"


async def _cancel_requested(is_cancelled: Optional[CancelFn]) -> bool:
    return bool(is_cancelled) and bool(await run_db(is_cancelled))


def _loop_scope(loop_id: str, phase: str, iteration: int = 0, requirement_id: str = "-") -> str:
    from core.harness.registry.capability_runtime import child_scope

    return child_scope("", "autonomous-loop", loop_id, phase, str(iteration), requirement_id)


def _env_int(name: str, default: int, *, floor: int = 1) -> int:
    try:
        return max(floor, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def _hard_max_iters() -> int:
    return _env_int("LOOP_HARD_MAX_ITERS", 500)


def _max_consecutive_infra() -> int:
    return _env_int("LOOP_MAX_CONSECUTIVE_INFRA", 6)


def _max_replans() -> int:
    return _env_int("LOOP_MAX_REPLANS", 2, floor=0)


def _wrapup_enabled() -> bool:
    return os.getenv("LOOP_WRAPUP", "true").strip().lower() in ("1", "true", "yes")


def _build_wrapup_prompt(objective: str, ledger: Dict[str, Any], in_project: bool) -> str:
    done = [r for r in ledger["requirements"] if r.get("passes")]
    undone = [r for r in ledger["requirements"] if not r.get("passes")]
    where = "项目文件夹" if in_project else "/workspace"
    return (
        "# 收尾交付（最后一轮，不再评审）\n"
        f"自主任务到此收尾。总目标：\n{objective}\n\n"
        "## 已完成并通过评审的需求\n"
        + ("\n".join(f"- {r['id']}: {r['description']}" for r in done) or "（无）")
        + "\n\n## 未完成的需求\n"
        + ("\n".join(f"- {r['id']}: {r['description']}" for r in undone) or "（无）")
        + f"\n\n## 你的任务\n1. 检查 {where} 里的现有成果，把**已完成部分**整合成对用户"
        "可直接使用的交付形态（该合并的合并、该注册 artifact 的注册"
        + ("、站点有改动就 publish_site 发新版" if in_project else "")
        + "）。\n2. 用中文给用户写一段简明收尾说明：交付了什么、在哪里取用、"
        "未完成的部分还差什么、建议下一步。**如实说明，不得声称未完成的已完成。**\n"
        "3. 只整合与说明，不要开工做新需求。"
    )


def _resolve_loop_policy(*, tenant_id: str, user_id: str = ""):
    from core.evolution.profiles.policies import load_loop_policy

    return load_loop_policy(tenant_id=tenant_id, user_id=user_id)


@dataclass
class LoopBudget:
    max_iters: int = 0
    max_wall_clock_s: float = 0.0
    max_tokens: int = 0
    max_subagents: int = 0

    def snapshot(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class LoopResult:
    status: str
    iterations: int
    final_score: Optional[float]
    tokens_spent: int
    wall_clock_s: float
    history: List[Dict[str, Any]] = field(default_factory=list)
    reason: str = ""


# ── Direct sandbox & git operations ───────────────────────────────────────────


async def _write_file(path: str, content: str, *, session_id: str, user_id: str) -> None:
    from core.sandbox import get_sandbox_provider

    try:
        await get_sandbox_provider().put_file(session_id, path, content, user_id=user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[loop] write_file %s failed: %s", path, exc)


async def _read_file(path: str, *, session_id: str, user_id: str) -> str:
    from core.sandbox import get_sandbox_provider

    try:
        data = await get_sandbox_provider().get_file(session_id, path, user_id=user_id)
        return bytes(data).decode("utf-8", "replace") if data else ""
    except Exception:  # noqa: BLE001
        return ""


async def _sbx_exec(cmd: str, *, session_id: str, user_id: str, timeout: int = 60) -> tuple[int, str, str]:
    from core.sandbox import ProcessRequest, SandboxConnectError, SandboxError, SandboxTimeoutError, get_sandbox_provider

    req = ProcessRequest(
        script_content=cmd, script_name="_loop_git.sh", language="bash",
        timeout=max(1, min(int(timeout), 300)), session_id=session_id, user_id=user_id,
    )
    try:
        res = await get_sandbox_provider().run_to_completion(req)
        return res.exit_code, res.stdout or "", res.stderr or ""
    except (SandboxTimeoutError, SandboxConnectError, SandboxError) as exc:
        logger.warning("[loop] sbx_exec failed: %s", exc)
        return -1, "", str(exc)


async def _git_run(session_id: str, user_id: str, body: str) -> tuple[int, str]:
    code, out, _ = await _sbx_exec(
        f"cd {_WORKSPACE} && git rev-parse --git-dir >/dev/null 2>&1 || exit 42; {body}",
        session_id=session_id, user_id=user_id,
    )
    return code, out.strip()


async def _git_init(session_id: str, user_id: str) -> bool:
    code, _, _ = await _sbx_exec(
        f"cd {_WORKSPACE} 2>/dev/null && command -v git >/dev/null 2>&1 || exit 42; "
        "git rev-parse --git-dir >/dev/null 2>&1 && exit 0; "
        "git init -q && git config user.email loop@agent.local && "
        "git config user.name loop && git add -A >/dev/null 2>&1; "
        "git commit -q -m baseline --allow-empty >/dev/null 2>&1 || true",
        session_id=session_id, user_id=user_id,
    )
    return code == 0


async def _git_checkpoint(session_id: str, user_id: str, msg: str) -> Optional[str]:
    code, out = await _git_run(
        session_id, user_id,
        f"git add -A >/dev/null 2>&1; git commit -q -m {json.dumps(msg)} --allow-empty >/dev/null 2>&1; git rev-parse --short HEAD",
    )
    return out if code == 0 and out else None


async def _git_worktree_changed(session_id: str, user_id: str) -> bool:
    code, out = await _git_run(session_id, user_id, "git status --porcelain 2>/dev/null | head -1")
    return code == 0 and bool(out)


async def _git_diff_stat(session_id: str, user_id: str) -> str:
    code, out = await _git_run(session_id, user_id, "git diff HEAD~1 HEAD --stat 2>/dev/null | tail -20")
    return out if code == 0 else ""


# ── Requirement ledger ────────────────────────────────────────────────────────


def _init_req_fields(requirements: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    defaults = {"passes": False, "evidence": "", "attempts": 0, "stalls": 0, "blocked": False, "check_cmd": "", "last_feedback": ""}
    for r in requirements:
        for k, v in defaults.items():
            r.setdefault(k, v)
    return requirements


def _new_ledger(objective: str, requirements: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"objective": objective, "iteration": 0, "requirements": _init_req_fields(requirements)}


async def _read_ledger(*, session_id: str, user_id: str, loop_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    raw = await _read_file(_LEDGER_PATH, session_id=session_id, user_id=user_id)
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return None
    if not (isinstance(obj, dict) and obj.get("requirements")):
        return None
    stamp = obj.get("loop_id")
    if loop_id and stamp != loop_id:
        logger.info("[loop %s] ignoring foreign sandbox ledger (stamped %s — recycled sandbox)", loop_id, stamp or "<none>")
        return None
    return obj


async def _write_ledger(ledger: Dict[str, Any], *, session_id: str, user_id: str) -> None:
    await _write_file(_LEDGER_PATH, json.dumps(ledger, ensure_ascii=False, indent=2), session_id=session_id, user_id=user_id)


def _next_requirement(ledger: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return next((r for r in ledger["requirements"] if not r.get("passes") and not r.get("blocked")), None)


def _has_blocked(ledger: Dict[str, Any]) -> bool:
    return any(r.get("blocked") and not r.get("passes") for r in ledger["requirements"])


def _pick_fresher_ledger(db_led: Optional[Dict[str, Any]], sbx_led: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if db_led and sbx_led:
        return sbx_led if int(sbx_led.get("iteration", 0) or 0) > int(db_led.get("iteration", 0) or 0) else db_led
    return db_led or sbx_led


def _progress_frac(ledger: Dict[str, Any]) -> str:
    reqs = ledger["requirements"]
    return f"{sum(1 for r in reqs if r.get('passes'))}/{len(reqs)}"


def _render_ledger_view(ledger: Dict[str, Any], *, current_id: str) -> str:
    return "\n".join(
        f"- [{'x' if r.get('passes') else ' '}] {r['id']}: {r['description']}{' ← 本轮' if r['id'] == current_id else ''}"
        for r in ledger["requirements"]
    )


def _loop_plan_event(objective: str, ledger: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "type": "loop_plan",
        "objective": objective,
        "requirements": [
            {"id": r["id"], "description": r["description"], "passes": bool(r.get("passes"))}
            for r in ledger["requirements"]
        ],
    }


# ── Worker iteration ──────────────────────────────────────────────────────────


async def _run_worker_iteration(
    *,
    prompt: str,
    session_id: str,
    user_id: str,
    model_name: Optional[str],
    model_provider_id: Optional[str] = None,
    worker_max_iters: int,
    enable_thinking: bool,
    chat_mode: Optional[str],
    emit: Optional[EmitFn],
    is_cancelled: Optional[CancelFn],
    project_ctx: Optional[Dict[str, Any]] = None,
    chat_id: Optional[str] = None,
    automation_run: bool = False,
    ontology_enabled: bool = False,
    ontology_runtime: Optional[Dict[str, Any]] = None,
    capability_scope: str = "",
) -> Dict[str, Any]:
    """Run a fresh tools-enabled agent bound to the persistent sandbox."""
    from core.llm.citations.allocator import AnchorAllocator, attach_allocator, collect_citation_dicts
    from core.llm.factory import create_agent_executor
    from core.llm.mcp.manager import close_clients
    from core.llm.runtime.streaming import StreamingAgent
    from core.ontology.output_review_state import requires_output_review
    from core.sandbox.sessions.keepalive import start_session_keepalive

    agent, clients = await create_agent_executor(
        current_user_id=user_id, model_name=model_name, model_provider_id=model_provider_id,
        sandbox_session_id=session_id, project_ctx=project_ctx, chat_id=chat_id,
        automation_run=automation_run, isolated=True, max_iters=worker_max_iters,
        ontology_runtime=ontology_runtime, tool_result_limit=loop_tool_result_limit(),
        capability_scope=capability_scope,
    )
    sa = StreamingAgent(agent, clients)
    text, tool_calls, trace, citations = "", 0, [], []
    anchor_allocator = AnchorAllocator()
    attach_allocator(agent, anchor_allocator)
    runtime = ontology_runtime or {"enabled": False, "packs": [], "review_level": "none"}
    hold_output = requires_output_review(runtime)
    keepalive_task = start_session_keepalive(session_id)
    next_cancel_poll = 0.0
    try:
        async for et, payload in sa.stream(
            [{"role": "user", "content": prompt}],
            {
                "user_id": user_id, "model_name": model_name or "", "enable_thinking": enable_thinking,
                "chat_mode": (chat_mode or "").lower(), "ontology_enabled": ontology_enabled, "ontology_runtime": runtime,
            },
        ):
            now = time.monotonic()
            if is_cancelled and now >= next_cancel_poll:
                next_cancel_poll = now + _STREAM_CANCEL_POLL_SEC
                if await _cancel_requested(is_cancelled):
                    break
            if et == "text_delta":
                text += payload
                if emit and not hold_output:
                    await emit({"type": "content", "event": "ai_message", "delta": payload})
            elif et == "thinking_delta" and emit:
                await emit({"type": "thinking", "delta": payload})
            elif et == "tool_call_start" and emit:
                await emit({"type": "tool_call_start", "tool_name": payload.get("name"), "tool_id": payload.get("id")})
            elif et == "tool_call_delta" and emit and payload.get("delta"):
                await emit({
                    "type": "tool_call_delta", "tool_name": payload.get("name"),
                    "tool_id": payload.get("id"), "arguments_delta": payload.get("delta"),
                })
            elif et == "tool_call":
                tool_calls += 1
                ev = {"type": "tool_call", "tool_name": payload.get("name"), "tool_id": payload.get("id"), "tool_args": payload.get("args")}
                trace.append(ev)
                if emit:
                    await emit(ev)
            elif et == "tool_result":
                tool_id, tool_content = payload.get("id"), payload.get("content")
                ev = {"type": "tool_result", "tool_name": payload.get("name"), "tool_id": tool_id, "result": tool_content}
                trace.append(ev)
                try:
                    parsed = json.loads(tool_content) if isinstance(tool_content, str) else tool_content
                    if isinstance(parsed, dict):
                        citations.extend(collect_citation_dicts(tool_id or "", anchor_allocator))
                except (json.JSONDecodeError, TypeError, ValueError):
                    pass
                if emit:
                    await emit(ev)
            elif et == "tool_pending" and emit:
                await emit({"type": "tool_pending", **(payload or {})})
            elif et == "error":
                logger.warning("[loop] worker stream error: %s", payload)
    finally:
        keepalive_task.cancel()
        usage = await sa.aget_usage()
        await close_clients(clients)

    if hold_output and text:
        from core.ontology.reviewer import review_ontology_output

        level = runtime.get("review_level", "checkpoint")
        if emit:
            await emit({"type": "ontology_review", "status": "started", "level": level})
        review = await review_ontology_output(
            task=prompt, answer=text, runtime=runtime, trace=trace, citations=citations,
            user_id=user_id, chat_id=chat_id, model_name=model_name, capability_scope=capability_scope,
        )
        text = review["answer"]
        if emit:
            await emit({"type": "ontology_review", "status": "completed", "level": level, "verdict": review["verdict"]})
            await emit({"type": "content", "event": "ai_message", "delta": text})
    return {"text": text, "tokens": int(usage.get("total_tokens", 0)), "tool_calls": tool_calls}


def _build_requirement_prompt(
    *, objective: str, ledger: Dict[str, Any], req: Dict[str, Any], seq: int,
    handoff: str, feedback: str, strategy_change: bool, in_project: bool,
    steering: Optional[List[str]] = None,
) -> str:
    workspace_note = (
        "\n## 工作区（当前项目文件夹）\n你已绑定到用户在输入框选定的**项目**——站点/前端"
        "工程的真实源码就在这个项目文件夹里。开工先列目录、读相关文件，在**已有源码**上继续改，"
        "**不要**从零重写、也不要把产出写到 /workspace 临时区（那样改动不会落到项目里）。"
        if in_project else
        "\n## 持久工作区\n你的文件保存在沙箱 /workspace，**跨迭代持久**且已是 git 仓库。"
        "开工先 `ls -la /workspace` 并读相关文件，在已有成果上继续，不要从零重写。"
    ) + (
        "\n⚠️ 大文件纪律：超过 3 万字符的文件**禁止整读进上下文**（读了也会被截断，"
        "还白白吃掉预算）。核验/定位一律用统计与抽样命令：`wc -m`、`grep -n/-c`、"
        "`head`/`tail`/`sed -n 'a,bp'`、`officecli read <file> --range`；要改哪段就只读哪段。"
        "被截断的工具结果全文都在 /workspace/.offload/ 里，需要时按路径查。"
    )
    parts = [
        f"# 自主任务（第 {seq} 轮 · 需求 {req['id']} · 总进度 {_progress_frac(ledger)}）",
        f"\n## 总目标\n{objective}",
        "\n## 需求账本（只读，你**无权**修改 feature_list.json）\n" + _render_ledger_view(ledger, current_id=req["id"]),
        (
            f"\n## 🎯 本轮唯一目标：完成需求 {req['id']}\n{req['description']}\n\n"
            "**只做这一条**。不要提前做别的需求、不要改需求账本——把这一条扎实做到位、"
            "落进真实文件（会有一个独立评审员打开你产出的文件逐条核验，光声称做了没用）。"
            + (
                f"\n本需求还有一条机检命令（driver 会亲自执行，退出码 0 才算数）：\n"
                f"`{req['check_cmd']}`\n完工前自己先跑一遍确认能过。"
                if req.get("check_cmd") else ""
            )
        ),
        workspace_note,
    ]
    if steering:
        parts.append("\n## 📣 用户临时指令（最高优先级，本轮必须遵循）\n" + "\n".join(f"- {s}" for s in steering))
    if handoff:
        parts.append(f"\n## 上一轮交接（git diff + 摘要）\n{handoff}")
    if feedback:
        parts.append("\n## 评审反馈（评审员亲自看了你上轮的真实产出，务必针对性改进）\n" + feedback)
    if strategy_change:
        parts.append(
            "\n## ⚠️ 停滞告警（自我修正）\n这条需求已连续多轮没通过评审。**不要再沿用同一思路**，"
            "本轮请**换一个根本不同的方法/实现/结构**重做，并简述为什么新思路能突破瓶颈。"
        )
    parts.append(
        "\n## 收尾\n完成后自检产出确已写进项目文件。若本项目是一个站点/前端工程且你改动了它，"
        "**务必调用 publish_site 发布新版**（带上现有 site_id 发新版），否则线上站点不会更新。"
        if in_project else
        "\n## 收尾\n完成后自行用 Bash 快速自检，确认本需求确已扎实落地。只做这一条能扎实完成的部分。"
    )
    return "\n".join(parts)


async def _make_handoff(worker_text: str, evidence: str, git_diff: str) -> str:
    summary = worker_text.strip()
    if len(summary) > 1000:
        summary = summary[:500] + "\n...\n" + summary[-400:]
    out = f"【本轮工作】\n{summary}\n\n【环境验证】\n{evidence.strip()[:500]}"
    return f"{out}\n\n【本轮改动 git diff --stat】\n{git_diff}" if git_diff else out


async def _emit(emit: Optional[EmitFn], event: Dict[str, Any]) -> None:
    if emit:
        try:
            await emit(event)
        except Exception:  # noqa: BLE001
            pass


# ── Main loop driver ──────────────────────────────────────────────────────────


async def run_autonomous_loop(
    *,
    loop_id: str,
    user_id: str,
    goal_spec: GoalSpec,
    budget: LoopBudget,
    model_name: Optional[str] = None,
    model_provider_id: Optional[str] = None,
    evaluator_model: Optional[str] = None,
    worker_max_iters: int = 15,
    session_id: Optional[str] = None,
    hitl_enabled: bool = False,
    enable_thinking: bool = False,
    chat_mode: Optional[str] = None,
    emit: Optional[EmitFn] = None,
    is_cancelled: Optional[CancelFn] = None,
    load_ledger: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    save_ledger: Optional[Callable[[Dict[str, Any]], None]] = None,
    poll_steering: Optional[SteeringFn] = None,
    project_ctx: Optional[Dict[str, Any]] = None,
    chat_id: Optional[str] = None,
    automation_run: bool = False,
    tenant_id: str = "default",
) -> LoopResult:
    """Drive an autonomous loop until all requirements pass, budget exhausts, or cancelled."""
    from core.ontology.runtime_policy import build_user_ontology_runtime

    session = session_id or f"loop-{loop_id}"
    policy = _resolve_loop_policy(tenant_id=tenant_id, user_id=user_id)
    strategy_change_after, max_attempts_per_req = policy.strategy_change_after, policy.max_attempts_per_requirement
    logger.info(
        "[loop %s] policy=%s tenant=%s change_after=%d max_attempts=%d budget_x%.2f",
        loop_id, policy.version, tenant_id, strategy_change_after, max_attempts_per_req, policy.budget_multiplier,
    )

    ontology_enabled, ontology_runtime = await run_db(build_user_ontology_runtime, user_id=user_id, task=goal_spec.objective)
    in_project, t0 = bool(project_ctx), time.monotonic()
    history: List[Dict[str, Any]] = []
    handoff = feedback = ""
    tokens_spent = seq = consecutive_infra = 0
    final_score: Optional[float] = None
    criteria: List[str] = list(goal_spec.acceptance_criteria or [])

    async def _persist_ledger(led: Dict[str, Any]) -> None:
        led["loop_id"] = loop_id
        await _write_ledger(led, session_id=session, user_id=user_id)
        if save_ledger:
            try:
                await run_db(save_ledger, led)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[loop %s] DB ledger mirror failed: %s", loop_id, exc)

    async def _call_worker(prompt: str, max_iters: int, scope: str) -> Dict[str, Any]:
        return await _run_worker_iteration(
            prompt=prompt, session_id=session, user_id=user_id, model_name=model_name,
            model_provider_id=model_provider_id, worker_max_iters=max_iters,
            enable_thinking=enable_thinking, chat_mode=chat_mode, emit=emit,
            is_cancelled=is_cancelled, project_ctx=project_ctx, chat_id=chat_id,
            automation_run=automation_run, ontology_enabled=ontology_enabled,
            ontology_runtime=ontology_runtime, capability_scope=scope,
        )

    async def _call_review(req: Dict[str, Any], worker_summary: str, machine_evidence: str, phase: str, *, second_pass: bool = False):
        extra = {"second_pass": True} if second_pass else {}
        return await review_requirement(
            objective=goal_spec.objective, requirement_desc=req["description"],
            acceptance_criteria=criteria, worker_summary=worker_summary,
            machine_evidence=machine_evidence, session_id=session, user_id=user_id,
            project_ctx=project_ctx, chat_id=chat_id, model_name=evaluator_model or model_name,
            requirement_id=req["id"], emit=emit, capability_scope=_loop_scope(loop_id, phase, seq, req["id"]),
            **extra,
        )

    await _emit(emit, {"type": "loop_started", "loop_id": loop_id, "objective": goal_spec.objective, "budget": budget.snapshot()})

    # ── Initializer / resume-from-checkpoint ─────────────────────────────────
    db_ledger: Optional[Dict[str, Any]] = None
    if load_ledger:
        try:
            db_ledger = await run_db(load_ledger)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[loop %s] DB ledger load failed: %s", loop_id, exc)
    sbx_ledger = await _read_ledger(session_id=session, user_id=user_id, loop_id=loop_id)
    ledger = _pick_fresher_ledger(db_ledger, sbx_ledger)
    if ledger is not None:
        ledger["loop_id"] = loop_id
        seq = int(ledger.get("iteration", 0) or 0)
        if ledger is not sbx_ledger:
            await _write_ledger(ledger, session_id=session, user_id=user_id)
        handoff = await _read_file(f"{_WORKSPACE}/handoffs.md", session_id=session, user_id=user_id)
        logger.info("[loop %s] RESUME from iter %d, progress %s (src=%s)", loop_id, seq, _progress_frac(ledger), "db" if ledger is db_ledger else "sandbox")
        await _emit(emit, {"type": "loop_resumed", "from_iteration": seq, "progress": _progress_frac(ledger)})
        await _emit(emit, _loop_plan_event(goal_spec.objective, ledger))
    else:
        await _git_init(session, user_id)
        survey = ""
        try:
            survey = await scout_workspace(
                objective=goal_spec.objective, session_id=session, user_id=user_id,
                project_ctx=project_ctx, chat_id=chat_id, model_name=evaluator_model,
                capability_scope=_loop_scope(loop_id, "scout"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[loop %s] scout failed: %s", loop_id, exc)
        if survey:
            await _emit(emit, {"type": "loop_scouted", "survey": survey[:800]})
        reqs = await plan_requirements(
            goal_spec=goal_spec, survey=survey, model_name=evaluator_model,
            user_id=user_id, capability_scope=_loop_scope(loop_id, "plan"),
        ) or await decompose_requirements(
            goal_spec=goal_spec, model_name=evaluator_model or "fast",
            user_id=user_id, capability_scope=_loop_scope(loop_id, "decompose"),
        )
        ledger = _new_ledger(goal_spec.objective, reqs)
        if survey:
            ledger["survey"] = survey
        await _persist_ledger(ledger)
        await _write_file(
            f"{_WORKSPACE}/PROGRESS.md",
            f"# 目标\n{goal_spec.objective}\n\n# 需求账本\n" + _render_ledger_view(ledger, current_id="") + "\n",
            session_id=session, user_id=user_id,
        )
        await _git_checkpoint(session, user_id, "loop: init feature_list")
        await _emit(emit, _loop_plan_event(goal_spec.objective, ledger))
        logger.info("[loop %s] init ledger with %d requirements", loop_id, len(ledger["requirements"]))

    if not criteria:
        criteria = list(ledger.get("criteria") or [])
    if not criteria:
        criteria = await extract_acceptance_criteria(
            objective=goal_spec.objective, model_name=evaluator_model or "fast",
            user_id=user_id, capability_scope=_loop_scope(loop_id, "criteria"),
        ) or [goal_spec.objective]
        ledger["criteria"] = criteria
        await _persist_ledger(ledger)

    def _budget_left() -> Optional[str]:
        if seq >= _hard_max_iters():
            return f"触发防失控硬后备（{_hard_max_iters()} 轮）——请检查任务是否根本无法收敛"
        if budget.max_iters > 0 and seq >= budget.max_iters:
            return f"达到最大迭代数 {budget.max_iters}"
        if budget.max_wall_clock_s > 0 and time.monotonic() - t0 >= budget.max_wall_clock_s:
            return f"达到最大墙钟 {budget.max_wall_clock_s}s"
        if budget.max_tokens > 0 and tokens_spent >= budget.max_tokens:
            return f"达到 token 预算 {budget.max_tokens}"
        return None

    status, reason = "running", ""
    while True:
        if await _cancel_requested(is_cancelled):
            status, reason = "cancelled", "外部取消"
            break
        req = _next_requirement(ledger)
        if req is None:
            if _has_blocked(ledger):
                status, reason = "budget_exhausted", f"部分需求多轮未通过评审（{_progress_frac(ledger)}）"
            else:
                status, reason = "completed", f"需求账本全部通过（{_progress_frac(ledger)}）"
            break
        if exhausted := _budget_left():
            status, reason = "budget_exhausted", exhausted
            break

        seq += 1
        ledger["iteration"] = seq
        steering: List[str] = []
        if poll_steering:
            try:
                steering = [s for s in (await run_db(poll_steering) or []) if str(s).strip()]
            except Exception as exc:  # noqa: BLE001
                logger.warning("[loop %s] poll_steering failed: %s", loop_id, exc)
        if steering:
            await _emit(emit, {"type": "loop_steering_consumed", "seq": seq, "messages": [s[:200] for s in steering]})
        await _emit(emit, {"type": "iteration_started", "seq": seq, "requirement_id": req["id"], "progress": _progress_frac(ledger)})
        logger.info("[loop %s] iter %d req=%s (%s)", loop_id, seq, req["id"], _progress_frac(ledger))

        prompt = _build_requirement_prompt(
            objective=goal_spec.objective, ledger=ledger, req=req, seq=seq, handoff=handoff, feedback=feedback,
            strategy_change=int(req.get("stalls", 0)) >= strategy_change_after, in_project=in_project, steering=steering,
        )
        try:
            work = await _call_worker(prompt, worker_max_iters, _loop_scope(loop_id, "worker", seq, req["id"]))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[loop %s] iter %d worker raised: %s", loop_id, seq, exc, exc_info=True)
            work = {"text": "", "tokens": 0, "tool_calls": 0, "_infra_error": str(exc)[:200]}
        tokens_spent += work["tokens"]
        if await _cancel_requested(is_cancelled):
            status, reason = "cancelled", "外部取消"
            break

        if not work["tokens"] and not work["tool_calls"] and not str(work.get("text") or "").strip():
            consecutive_infra += 1
            if consecutive_infra >= _max_consecutive_infra():
                status = "failed"
                reason = f"连续 {consecutive_infra} 轮零产出/异常（疑似模型网关或沙箱持续故障），已熔断。排除环境故障后可「继续」从断点续跑。"
                break
            logger.warning(
                "[loop %s] iter %d req=%s produced nothing (infra failure %d/%d) — not counted as attempt; backing off 30s",
                loop_id, seq, req["id"], consecutive_infra, _max_consecutive_infra(),
            )
            await _emit(emit, {
                "type": "iteration_evaluated", "seq": seq, "requirement_id": req["id"],
                "verdict": "infra_retry", "tool_calls": 0, "tokens": 0,
                "reason": "本轮无任何产出（疑似模型/网关故障），不计入尝试，稍后重试"
                + (f"：{work.get('_infra_error')}" if work.get("_infra_error") else ""),
            })
            await asyncio.sleep(30)
            continue

        consecutive_infra = 0
        req["attempts"] = int(req.get("attempts", 0)) + 1

        check_cmd = str(req.get("check_cmd") or "").strip()
        check_passed: Optional[bool] = None
        machine_evidence = ""
        if check_cmd:
            _code, _out, _err = await _sbx_exec(check_cmd, session_id=session, user_id=user_id, timeout=90)
            check_passed = _code == 0
            tail = (_out or _err or "").strip()[-500:]
            machine_evidence = f"driver 已执行机检命令 `{check_cmd}`，退出码 {_code}" + (f"，输出尾部：{tail}" if tail else "")
            await _emit(emit, {
                "type": "loop_check", "seq": seq, "requirement_id": req["id"],
                "cmd": check_cmd, "exit_code": _code, "passed": check_passed,
            })

        if check_passed is False:
            review = {
                "verdict": CONTINUE, "criteria_hit": [], "evidence": machine_evidence,
                "progress": await _git_worktree_changed(session, user_id),
                "feedback": f"机检未通过：{machine_evidence}。修复到该命令退出码为 0 再收工。",
            }
        else:
            review = await _call_review(req, work["text"], machine_evidence, "review")
        verdict, evidence = review.get("verdict"), review.get("evidence", "")

        rec = {
            "seq": seq, "requirement_id": req["id"], "verdict": verdict,
            "tool_calls": work["tool_calls"], "tokens": work["tokens"],
            "reason": review.get("feedback", ""), "decided_by": "reviewer",
        }
        history.append(rec)
        await _emit(emit, {"type": "iteration_evaluated", **rec, "evidence": evidence[:600]})
        logger.info("[loop %s] iter %d req=%s verdict=%s (attempt %d)", loop_id, seq, req["id"], verdict, req["attempts"])

        passed = False
        if verdict == DONE:
            flip_completes = all(r.get("passes") or r.get("blocked") or r["id"] == req["id"] for r in ledger["requirements"])
            if check_passed is True and not flip_completes:
                passed = True
            else:
                confirm = await _call_review(req, work["text"], machine_evidence, "confirm", second_pass=True)
                if confirm.get("verdict") == DONE:
                    passed = True
                    evidence = confirm.get("evidence") or evidence
                else:
                    rec["reason"] += "（二次复核未通过，继续）"
                    logger.info("[loop %s] req %s done 被二次复核驳回", loop_id, req["id"])

        if not passed and verdict == NEED_HUMAN and hitl_enabled:
            await _persist_ledger(ledger)
            status, reason = "awaiting_human", review.get("feedback", "评审请求人工确认")
            await _emit(emit, {"type": "loop_awaiting_human", "seq": seq, "reason": reason})
            break

        if passed:
            req["passes"], req["evidence"] = True, evidence[:800]
            git_sha = await _git_checkpoint(session, user_id, f"loop: {req['id']} passed")
            await _emit(emit, {"type": "requirement_passed", "requirement_id": req["id"], "progress": _progress_frac(ledger), "commit": git_sha})
            logger.info("[loop %s] ✓ %s passed (%s) commit=%s", loop_id, req["id"], _progress_frac(ledger), git_sha)
        else:
            req["stalls"] = 0 if bool(review.get("progress")) else int(req.get("stalls", 0)) + 1
            stalled = int(req.get("stalls", 0)) >= max_attempts_per_req
            runaway = int(req.get("attempts", 0)) >= max_attempts_per_req * 3
            if stalled or runaway:
                if hitl_enabled:
                    await _persist_ledger(ledger)
                    status = "awaiting_human"
                    reason = (
                        f"需求 {req['id']} 连续 {req['stalls']} 轮无实质推进，请人工介入"
                        if stalled else f"需求 {req['id']} 已尝试 {req['attempts']} 轮仍未通过评审，请人工介入"
                    )
                    await _emit(emit, {"type": "loop_awaiting_human", "seq": seq, "reason": reason})
                    break
                req["blocked"] = True
                req["last_feedback"] = str(review.get("feedback", "") or "")[:400]
                await _emit(emit, {
                    "type": "loop_stagnation", "seq": seq, "requirement_id": req["id"],
                    "attempts": req["attempts"], "stalls": req["stalls"],
                })
                logger.info("[loop %s] req %s blocked after %d attempts (%d consecutive stalls)", loop_id, req["id"], req["attempts"], req["stalls"])
                if int(ledger.get("replans", 0) or 0) < _max_replans():
                    new_reqs = await replan_remaining(
                        goal_spec=goal_spec, ledger=ledger, survey=str(ledger.get("survey", "") or ""),
                        model_name=evaluator_model, user_id=user_id,
                        capability_scope=_loop_scope(loop_id, "replan", seq, str(ledger.get("replans", 0))),
                    )
                    if new_reqs:
                        ledger["replans"] = int(ledger.get("replans", 0) or 0) + 1
                        ledger["requirements"] = _init_req_fields(new_reqs)
                        feedback = handoff = ""
                        await _persist_ledger(ledger)
                        await _emit(emit, {"type": "loop_replanned", "seq": seq, "replans": ledger["replans"]})
                        await _emit(emit, _loop_plan_event(goal_spec.objective, ledger))
                        logger.info("[loop %s] REPLANNED (#%d): %d requirements", loop_id, ledger["replans"], len(ledger["requirements"]))
                        continue

        if passed:
            feedback = ""
        else:
            feedback = review.get("feedback", "")
            req["last_feedback"] = feedback[:400]

        git_diff = await _git_diff_stat(session, user_id)
        if passed:
            handoff = f"【上一需求 {req['id']} 已完成并通过评审】" + (f"\n【其改动 git diff --stat】\n{git_diff}" if git_diff else "")
        else:
            handoff = await _make_handoff(work["text"], evidence, git_diff)
        await asyncio.gather(
            _persist_ledger(ledger),
            _write_file(
                f"{_WORKSPACE}/handoffs.md",
                f"# 第 {seq} 轮交接（需求 {req['id']} · 进度 {_progress_frac(ledger)}）\nverdict={verdict} passed={passed}\n\n{handoff}\n",
                session_id=session, user_id=user_id,
            ),
            _write_file(f"{_WORKSPACE}/PROGRESS.md", _render_progress(goal_spec, ledger, history), session_id=session, user_id=user_id),
        )

    if status == "budget_exhausted" and _wrapup_enabled():
        if sum(1 for r in ledger["requirements"] if r.get("passes")) and not await _cancel_requested(is_cancelled):
            await _emit(emit, {"type": "loop_wrapup_started", "progress": _progress_frac(ledger)})
            try:
                wrap = await _call_worker(
                    _build_wrapup_prompt(goal_spec.objective, ledger, in_project),
                    max(6, worker_max_iters // 2), _loop_scope(loop_id, "wrapup", seq),
                )
                tokens_spent += wrap["tokens"]
            except Exception as exc:  # noqa: BLE001
                logger.warning("[loop %s] wrapup iteration failed: %s", loop_id, exc)

    await _persist_ledger(ledger)
    if final_score is None and ledger["requirements"]:
        reqs = ledger["requirements"]
        final_score = round(sum(1 for r in reqs if r.get("passes")) / len(reqs), 4)

    wall = time.monotonic() - t0
    result = LoopResult(
        status=status, iterations=seq, final_score=final_score,
        tokens_spent=tokens_spent, wall_clock_s=round(wall, 1), history=history, reason=reason,
    )
    await _emit(emit, {
        "type": "loop_completed", "status": status, "iterations": seq, "final_score": final_score,
        "tokens_spent": tokens_spent, "wall_clock_s": result.wall_clock_s,
        "reason": reason, "progress": _progress_frac(ledger),
    })
    logger.info(
        "[loop %s] DONE status=%s iters=%d progress=%s score=%s tokens=%d wall=%.1fs",
        loop_id, status, seq, _progress_frac(ledger), final_score, tokens_spent, wall,
    )
    return result


def _render_progress(goal_spec: GoalSpec, ledger: Dict[str, Any], history: List[Dict[str, Any]]) -> str:
    lines = [
        f"# 目标\n{goal_spec.objective}\n",
        f"# 需求账本（{_progress_frac(ledger)}）",
        _render_ledger_view(ledger, current_id=""),
        "",
        "# 迭代日志",
    ]
    for h in history[-30:]:
        lines.append(f"- iter {h['seq']} [{h['requirement_id']}] {h['verdict']} · tools={h['tool_calls']} · {h['reason'][:120]}")
    return "\n".join(lines) + "\n"

"""Autonomous Loop driver — run-level self-driving loop with requirement ledger, reviewer, and git checkpoints."""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional

from core.foundation.db.threads import run_db
from core.foundation.infra.logging import get_logger
from orchestration.loops.constants import CONTINUE, DONE, NEED_HUMAN
from orchestration.loops.planner import plan_requirements, replan_remaining, scout_workspace
from orchestration.loops.prompts import (
    build_requirement_prompt,
    build_wrapup_prompt,
    progress_fraction,
    render_ledger_view,
    render_progress,
)
from orchestration.loops.requirements import GoalSpec, decompose_requirements, extract_acceptance_criteria
from orchestration.loops.reviewer import EmitFn, emit_quietly as _emit, review_requirement
from orchestration.loops.worker import CancelFn, cancel_requested, run_worker_iteration

logger = get_logger(__name__)

SteeringFn = Callable[[], List[str]]

_WORKSPACE = "/workspace"
_LEDGER_PATH = f"{_WORKSPACE}/feature_list.json"


def _loop_scope(loop_id: str, phase: str, iteration: int = 0, requirement_id: str = "-") -> str:
    from core.foundation.harness.registry.capability_runtime import child_scope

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
    from core.workspace.sandbox import get_sandbox_provider

    try:
        await get_sandbox_provider().put_file(session_id, path, content, user_id=user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[loop] write_file %s failed: %s", path, exc)


async def _read_file(path: str, *, session_id: str, user_id: str) -> str:
    from core.workspace.sandbox import get_sandbox_provider

    try:
        data = await get_sandbox_provider().get_file(session_id, path, user_id=user_id)
        return bytes(data).decode("utf-8", "replace") if data else ""
    except Exception:  # noqa: BLE001
        return ""


async def _sbx_exec(cmd: str, *, session_id: str, user_id: str, timeout: int = 60) -> tuple[int, str, str]:
    from core.workspace.sandbox import ProcessRequest, SandboxConnectError, SandboxError, SandboxTimeoutError, get_sandbox_provider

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


def _loop_plan_event(objective: str, ledger: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "type": "loop_plan",
        "objective": objective,
        "requirements": [
            {"id": r["id"], "description": r["description"], "passes": bool(r.get("passes"))}
            for r in ledger["requirements"]
        ],
    }


async def _make_handoff(worker_text: str, evidence: str, git_diff: str) -> str:
    summary = worker_text.strip()
    if len(summary) > 1000:
        summary = summary[:500] + "\n...\n" + summary[-400:]
    out = f"【本轮工作】\n{summary}\n\n【环境验证】\n{evidence.strip()[:500]}"
    return f"{out}\n\n【本轮改动 git diff --stat】\n{git_diff}" if git_diff else out


# ── Main loop driver ──────────────────────────────────────────────────────────


@dataclass
class _Work:
    """One worker round's output and how it was judged."""

    text: str
    tokens: int
    tool_calls: int
    machine_evidence: str = ""
    check_passed: Optional[bool] = None
    review: Dict[str, Any] = field(default_factory=dict)
    evidence: str = ""
    passed: bool = False


# (status, reason) of a loop that ends here.
_Stop = tuple[str, str]


@dataclass
class _Loop:
    """One run of a loop: its fixed inputs, and the state each round hands to the next."""

    loop_id: str
    user_id: str
    goal: GoalSpec
    budget: LoopBudget
    session: str
    policy: Any
    model_name: Optional[str]
    model_provider_id: Optional[str]
    evaluator_model: Optional[str]
    worker_max_iters: int
    hitl_enabled: bool
    enable_thinking: bool
    chat_mode: Optional[str]
    emit_event: Optional[EmitFn]
    is_cancelled: Optional[CancelFn]
    load_ledger: Optional[Callable[[], Optional[Dict[str, Any]]]]
    save_ledger: Optional[Callable[[Dict[str, Any]], None]]
    poll_steering: Optional[SteeringFn]
    project_ctx: Optional[Dict[str, Any]]
    chat_id: Optional[str]
    automation_run: bool
    ontology_enabled: bool
    ontology_runtime: Optional[Dict[str, Any]]

    ledger: Dict[str, Any] = field(default_factory=dict)
    criteria: List[str] = field(default_factory=list)
    history: List[Dict[str, Any]] = field(default_factory=list)
    handoff: str = ""
    feedback: str = ""
    seq: int = 0
    tokens_spent: int = 0
    consecutive_infra: int = 0
    started: float = field(default_factory=time.monotonic)

    # ── Shared by every phase ────────────────────────────────────────────────

    async def emit(self, event: Dict[str, Any]) -> None:
        await _emit(self.emit_event, event)

    async def cancel_requested(self) -> bool:
        return await cancel_requested(self.is_cancelled)

    def scope(self, phase: str, iteration: int = 0, requirement_id: str = "-") -> str:
        return _loop_scope(self.loop_id, phase, iteration, requirement_id)

    async def write(self, name: str, content: str) -> None:
        await _write_file(f"{_WORKSPACE}/{name}", content, session_id=self.session, user_id=self.user_id)

    async def persist_ledger(self) -> None:
        self.ledger["loop_id"] = self.loop_id
        await _write_ledger(self.ledger, session_id=self.session, user_id=self.user_id)
        if self.save_ledger:
            try:
                await run_db(self.save_ledger, self.ledger)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[loop %s] DB ledger mirror failed: %s", self.loop_id, exc)

    async def call_worker(self, prompt: str, max_iters: int, scope: str) -> Dict[str, Any]:
        return await run_worker_iteration(
            prompt=prompt, session_id=self.session, user_id=self.user_id, model_name=self.model_name,
            model_provider_id=self.model_provider_id, worker_max_iters=max_iters,
            enable_thinking=self.enable_thinking, chat_mode=self.chat_mode, emit=self.emit_event,
            is_cancelled=self.is_cancelled, project_ctx=self.project_ctx, chat_id=self.chat_id,
            automation_run=self.automation_run, ontology_enabled=self.ontology_enabled,
            ontology_runtime=self.ontology_runtime, capability_scope=scope,
        )

    async def call_review(self, req: Dict[str, Any], work: _Work, phase: str, *, second_pass: bool = False):
        return await review_requirement(
            objective=self.goal.objective, requirement_desc=req["description"],
            acceptance_criteria=self.criteria, worker_summary=work.text,
            machine_evidence=work.machine_evidence, session_id=self.session, user_id=self.user_id,
            project_ctx=self.project_ctx, chat_id=self.chat_id, model_name=self.evaluator_model or self.model_name,
            second_pass=second_pass, requirement_id=req["id"], emit=self.emit_event,
            capability_scope=self.scope(phase, self.seq, req["id"]),
        )

    # ── Opening: resume from a checkpoint, or scout and plan ─────────────────

    async def open(self) -> None:
        await self.emit({
            "type": "loop_started", "loop_id": self.loop_id,
            "objective": self.goal.objective, "budget": self.budget.snapshot(),
        })
        if not await self._resume():
            await self._plan()
        await self._settle_criteria()

    async def _resume(self) -> bool:
        db_ledger: Optional[Dict[str, Any]] = None
        if self.load_ledger:
            try:
                db_ledger = await run_db(self.load_ledger)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[loop %s] DB ledger load failed: %s", self.loop_id, exc)
        sbx_ledger = await _read_ledger(session_id=self.session, user_id=self.user_id, loop_id=self.loop_id)
        ledger = _pick_fresher_ledger(db_ledger, sbx_ledger)
        if ledger is None:
            return False
        ledger["loop_id"] = self.loop_id
        self.ledger = ledger
        self.seq = int(ledger.get("iteration", 0) or 0)
        if ledger is not sbx_ledger:
            await _write_ledger(ledger, session_id=self.session, user_id=self.user_id)
        self.handoff = await _read_file(f"{_WORKSPACE}/handoffs.md", session_id=self.session, user_id=self.user_id)
        progress = progress_fraction(ledger)
        logger.info(
            "[loop %s] RESUME from iter %d, progress %s (src=%s)",
            self.loop_id, self.seq, progress, "db" if ledger is db_ledger else "sandbox",
        )
        await self.emit({"type": "loop_resumed", "from_iteration": self.seq, "progress": progress})
        await self.emit(_loop_plan_event(self.goal.objective, ledger))
        return True

    async def _plan(self) -> None:
        await _git_init(self.session, self.user_id)
        survey = ""
        try:
            survey = await scout_workspace(
                objective=self.goal.objective, session_id=self.session, user_id=self.user_id,
                project_ctx=self.project_ctx, chat_id=self.chat_id, model_name=self.evaluator_model,
                capability_scope=self.scope("scout"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[loop %s] scout failed: %s", self.loop_id, exc)
        if survey:
            await self.emit({"type": "loop_scouted", "survey": survey[:800]})
        requirements = await plan_requirements(
            goal_spec=self.goal, survey=survey, model_name=self.evaluator_model,
            user_id=self.user_id, capability_scope=self.scope("plan"),
        ) or await decompose_requirements(
            goal_spec=self.goal, model_name=self.evaluator_model or "fast",
            user_id=self.user_id, capability_scope=self.scope("decompose"),
        )
        self.ledger = _new_ledger(self.goal.objective, requirements)
        if survey:
            self.ledger["survey"] = survey
        await self.persist_ledger()
        await self.write(
            "PROGRESS.md",
            f"# 目标\n{self.goal.objective}\n\n# 需求账本\n" + render_ledger_view(self.ledger, current_id="") + "\n",
        )
        await _git_checkpoint(self.session, self.user_id, "loop: init feature_list")
        await self.emit(_loop_plan_event(self.goal.objective, self.ledger))
        logger.info("[loop %s] init ledger with %d requirements", self.loop_id, len(self.ledger["requirements"]))

    async def _settle_criteria(self) -> None:
        self.criteria = list(self.goal.acceptance_criteria or []) or list(self.ledger.get("criteria") or [])
        if self.criteria:
            return
        self.criteria = await extract_acceptance_criteria(
            objective=self.goal.objective, model_name=self.evaluator_model or "fast",
            user_id=self.user_id, capability_scope=self.scope("criteria"),
        ) or [self.goal.objective]
        self.ledger["criteria"] = self.criteria
        await self.persist_ledger()

    # ── Rounds: one requirement worked on, judged and settled ────────────────

    async def run(self) -> _Stop:
        while True:
            if await self.cancel_requested():
                return "cancelled", "外部取消"
            req = _next_requirement(self.ledger)
            if req is None:
                progress = progress_fraction(self.ledger)
                if _has_blocked(self.ledger):
                    return "budget_exhausted", f"部分需求多轮未通过评审（{progress}）"
                return "completed", f"需求账本全部通过（{progress}）"
            if exhausted := self._exhausted_budget():
                return "budget_exhausted", exhausted
            if stop := await self._round(req):
                return stop

    def _exhausted_budget(self) -> Optional[str]:
        budget = self.budget
        if self.seq >= _hard_max_iters():
            return f"触发防失控硬后备（{_hard_max_iters()} 轮）——请检查任务是否根本无法收敛"
        if budget.max_iters > 0 and self.seq >= budget.max_iters:
            return f"达到最大迭代数 {budget.max_iters}"
        if budget.max_wall_clock_s > 0 and time.monotonic() - self.started >= budget.max_wall_clock_s:
            return f"达到最大墙钟 {budget.max_wall_clock_s}s"
        if budget.max_tokens > 0 and self.tokens_spent >= budget.max_tokens:
            return f"达到 token 预算 {budget.max_tokens}"
        return None

    async def _round(self, req: Dict[str, Any]) -> Optional[_Stop]:
        self.seq += 1
        self.ledger["iteration"] = self.seq
        output = await self._work_on(req)
        self.tokens_spent += output["tokens"]
        if await self.cancel_requested():
            return "cancelled", "外部取消"
        if not output["tokens"] and not output["tool_calls"] and not str(output.get("text") or "").strip():
            return await self._back_off(req, output)
        self.consecutive_infra = 0
        req["attempts"] = int(req.get("attempts", 0)) + 1

        work = _Work(text=output["text"], tokens=output["tokens"], tool_calls=output["tool_calls"])
        await self._judge(req, work)
        if not work.passed:
            if work.review.get("verdict") == NEED_HUMAN and self.hitl_enabled:
                return await self._await_human(work.review.get("feedback", "评审请求人工确认"))
            stop, replanned = await self._settle_failure(req, work)
            if stop or replanned:
                return stop
        await self._hand_over(req, work)
        return None

    async def _work_on(self, req: Dict[str, Any]) -> Dict[str, Any]:
        steering: List[str] = []
        if self.poll_steering:
            try:
                steering = [s for s in (await run_db(self.poll_steering) or []) if str(s).strip()]
            except Exception as exc:  # noqa: BLE001
                logger.warning("[loop %s] poll_steering failed: %s", self.loop_id, exc)
        if steering:
            await self.emit({"type": "loop_steering_consumed", "seq": self.seq, "messages": [s[:200] for s in steering]})
        progress = progress_fraction(self.ledger)
        await self.emit({"type": "iteration_started", "seq": self.seq, "requirement_id": req["id"], "progress": progress})
        logger.info("[loop %s] iter %d req=%s (%s)", self.loop_id, self.seq, req["id"], progress)

        prompt = build_requirement_prompt(
            objective=self.goal.objective, ledger=self.ledger, req=req, seq=self.seq,
            handoff=self.handoff, feedback=self.feedback,
            strategy_change=int(req.get("stalls", 0)) >= self.policy.strategy_change_after,
            in_project=bool(self.project_ctx), steering=steering,
        )
        try:
            return await self.call_worker(prompt, self.worker_max_iters, self.scope("worker", self.seq, req["id"]))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[loop %s] iter %d worker raised: %s", self.loop_id, self.seq, exc, exc_info=True)
            return {"text": "", "tokens": 0, "tool_calls": 0, "_infra_error": str(exc)[:200]}

    async def _back_off(self, req: Dict[str, Any], output: Dict[str, Any]) -> Optional[_Stop]:
        """A round without any output is an outage, not an attempt; too many in a row end the loop."""
        self.consecutive_infra += 1
        if self.consecutive_infra >= _max_consecutive_infra():
            return "failed", (
                f"连续 {self.consecutive_infra} 轮零产出/异常（疑似模型网关或沙箱持续故障），已熔断。"
                "排除环境故障后可「继续」从断点续跑。"
            )
        logger.warning(
            "[loop %s] iter %d req=%s produced nothing (infra failure %d/%d) — not counted as attempt; backing off 30s",
            self.loop_id, self.seq, req["id"], self.consecutive_infra, _max_consecutive_infra(),
        )
        error = output.get("_infra_error")
        await self.emit({
            "type": "iteration_evaluated", "seq": self.seq, "requirement_id": req["id"],
            "verdict": "infra_retry", "tool_calls": 0, "tokens": 0,
            "reason": "本轮无任何产出（疑似模型/网关故障），不计入尝试，稍后重试" + (f"：{error}" if error else ""),
        })
        await asyncio.sleep(30)
        return None

    async def _judge(self, req: Dict[str, Any], work: _Work) -> None:
        """Machine check, review, and a second review before a requirement counts as passed."""
        await self._machine_check(req, work)
        if work.check_passed is False:
            work.review = {
                "verdict": CONTINUE, "criteria_hit": [], "evidence": work.machine_evidence,
                "progress": await _git_worktree_changed(self.session, self.user_id),
                "feedback": f"机检未通过：{work.machine_evidence}。修复到该命令退出码为 0 再收工。",
            }
        else:
            work.review = await self.call_review(req, work, "review")
        verdict, work.evidence = work.review.get("verdict"), work.review.get("evidence", "")

        record = {
            "seq": self.seq, "requirement_id": req["id"], "verdict": verdict,
            "tool_calls": work.tool_calls, "tokens": work.tokens,
            "reason": work.review.get("feedback", ""), "decided_by": "reviewer",
        }
        self.history.append(record)
        await self.emit({"type": "iteration_evaluated", **record, "evidence": work.evidence[:600]})
        logger.info(
            "[loop %s] iter %d req=%s verdict=%s (attempt %d)",
            self.loop_id, self.seq, req["id"], verdict, req["attempts"],
        )
        if verdict != DONE:
            return
        completes_ledger = all(
            r.get("passes") or r.get("blocked") or r["id"] == req["id"] for r in self.ledger["requirements"]
        )
        if work.check_passed is True and not completes_ledger:
            work.passed = True
            return
        confirm = await self.call_review(req, work, "confirm", second_pass=True)
        if confirm.get("verdict") == DONE:
            work.passed = True
            work.evidence = confirm.get("evidence") or work.evidence
        else:
            record["reason"] += "（二次复核未通过，继续）"
            logger.info("[loop %s] req %s done 被二次复核驳回", self.loop_id, req["id"])

    async def _machine_check(self, req: Dict[str, Any], work: _Work) -> None:
        command = str(req.get("check_cmd") or "").strip()
        if not command:
            return
        code, out, err = await _sbx_exec(command, session_id=self.session, user_id=self.user_id, timeout=90)
        work.check_passed = code == 0
        tail = (out or err or "").strip()[-500:]
        work.machine_evidence = f"driver 已执行机检命令 `{command}`，退出码 {code}" + (f"，输出尾部：{tail}" if tail else "")
        await self.emit({
            "type": "loop_check", "seq": self.seq, "requirement_id": req["id"],
            "cmd": command, "exit_code": code, "passed": work.check_passed,
        })

    async def _await_human(self, reason: str) -> _Stop:
        await self.persist_ledger()
        await self.emit({"type": "loop_awaiting_human", "seq": self.seq, "reason": reason})
        return "awaiting_human", reason

    async def _settle_failure(self, req: Dict[str, Any], work: _Work) -> tuple[Optional[_Stop], bool]:
        """Count the stall; past the limits ask a human, or block the requirement and replan.

        Returns ``(stop, replanned)``: a replanned ledger has no use for this round's handoff.
        """
        req["stalls"] = 0 if bool(work.review.get("progress")) else int(req.get("stalls", 0)) + 1
        limit = self.policy.max_attempts_per_requirement
        stalled = int(req.get("stalls", 0)) >= limit
        if not stalled and int(req.get("attempts", 0)) < limit * 3:
            return None, False
        if self.hitl_enabled:
            return await self._await_human(
                f"需求 {req['id']} 连续 {req['stalls']} 轮无实质推进，请人工介入"
                if stalled else f"需求 {req['id']} 已尝试 {req['attempts']} 轮仍未通过评审，请人工介入"
            ), False
        req["blocked"] = True
        req["last_feedback"] = str(work.review.get("feedback", "") or "")[:400]
        await self.emit({
            "type": "loop_stagnation", "seq": self.seq, "requirement_id": req["id"],
            "attempts": req["attempts"], "stalls": req["stalls"],
        })
        logger.info(
            "[loop %s] req %s blocked after %d attempts (%d consecutive stalls)",
            self.loop_id, req["id"], req["attempts"], req["stalls"],
        )
        return None, await self._replan()

    async def _replan(self) -> bool:
        replans = int(self.ledger.get("replans", 0) or 0)
        if replans >= _max_replans():
            return False
        requirements = await replan_remaining(
            goal_spec=self.goal, ledger=self.ledger, survey=str(self.ledger.get("survey", "") or ""),
            model_name=self.evaluator_model, user_id=self.user_id,
            capability_scope=self.scope("replan", self.seq, str(self.ledger.get("replans", 0))),
        )
        if not requirements:
            return False
        self.ledger["replans"] = replans + 1
        self.ledger["requirements"] = _init_req_fields(requirements)
        self.feedback = self.handoff = ""
        await self.persist_ledger()
        await self.emit({"type": "loop_replanned", "seq": self.seq, "replans": self.ledger["replans"]})
        await self.emit(_loop_plan_event(self.goal.objective, self.ledger))
        logger.info(
            "[loop %s] REPLANNED (#%d): %d requirements",
            self.loop_id, self.ledger["replans"], len(self.ledger["requirements"]),
        )
        return True

    async def _hand_over(self, req: Dict[str, Any], work: _Work) -> None:
        """Checkpoint a passed requirement and leave the next round its feedback and handoff."""
        if work.passed:
            req["passes"], req["evidence"] = True, work.evidence[:800]
            commit = await _git_checkpoint(self.session, self.user_id, f"loop: {req['id']} passed")
            progress = progress_fraction(self.ledger)
            await self.emit({"type": "requirement_passed", "requirement_id": req["id"], "progress": progress, "commit": commit})
            logger.info("[loop %s] ✓ %s passed (%s) commit=%s", self.loop_id, req["id"], progress, commit)
            self.feedback = ""
        else:
            self.feedback = work.review.get("feedback", "")
            req["last_feedback"] = self.feedback[:400]

        git_diff = await _git_diff_stat(self.session, self.user_id)
        if work.passed:
            self.handoff = f"【上一需求 {req['id']} 已完成并通过评审】" + (f"\n【其改动 git diff --stat】\n{git_diff}" if git_diff else "")
        else:
            self.handoff = await _make_handoff(work.text, work.evidence, git_diff)
        await asyncio.gather(
            self.persist_ledger(),
            self.write(
                "handoffs.md",
                f"# 第 {self.seq} 轮交接（需求 {req['id']} · 进度 {progress_fraction(self.ledger)}）\n"
                f"verdict={work.review.get('verdict')} passed={work.passed}\n\n{self.handoff}\n",
            ),
            self.write("PROGRESS.md", render_progress(self.goal, self.ledger, self.history)),
        )

    # ── Closing: wrap up what passed and report ──────────────────────────────

    async def close(self, status: str, reason: str) -> LoopResult:
        if status == "budget_exhausted" and _wrapup_enabled():
            await self._wrap_up()
        await self.persist_ledger()
        requirements = self.ledger["requirements"]
        passed = sum(1 for r in requirements if r.get("passes"))
        final_score = round(passed / len(requirements), 4) if requirements else None
        wall = time.monotonic() - self.started
        result = LoopResult(
            status=status, iterations=self.seq, final_score=final_score, tokens_spent=self.tokens_spent,
            wall_clock_s=round(wall, 1), history=self.history, reason=reason,
        )
        progress = progress_fraction(self.ledger)
        await self.emit({
            "type": "loop_completed", "status": status, "iterations": self.seq, "final_score": final_score,
            "tokens_spent": self.tokens_spent, "wall_clock_s": result.wall_clock_s,
            "reason": reason, "progress": progress,
        })
        logger.info(
            "[loop %s] DONE status=%s iters=%d progress=%s score=%s tokens=%d wall=%.1fs",
            self.loop_id, status, self.seq, progress, final_score, self.tokens_spent, wall,
        )
        return result

    async def _wrap_up(self) -> None:
        if not any(r.get("passes") for r in self.ledger["requirements"]) or await self.cancel_requested():
            return
        await self.emit({"type": "loop_wrapup_started", "progress": progress_fraction(self.ledger)})
        try:
            wrap = await self.call_worker(
                build_wrapup_prompt(self.goal.objective, self.ledger, bool(self.project_ctx)),
                max(6, self.worker_max_iters // 2), self.scope("wrapup", self.seq),
            )
            self.tokens_spent += wrap["tokens"]
        except Exception as exc:  # noqa: BLE001
            logger.warning("[loop %s] wrapup iteration failed: %s", self.loop_id, exc)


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
    from core.ontology.enforcement.runtime_policy import build_user_ontology_runtime

    policy = await run_db(_resolve_loop_policy, tenant_id=tenant_id, user_id=user_id)
    logger.info(
        "[loop %s] policy=%s tenant=%s change_after=%d max_attempts=%d budget_x%.2f",
        loop_id, policy.version, tenant_id, policy.strategy_change_after,
        policy.max_attempts_per_requirement, policy.budget_multiplier,
    )
    ontology_enabled, ontology_runtime = await run_db(build_user_ontology_runtime, user_id=user_id, task=goal_spec.objective)
    loop = _Loop(
        loop_id=loop_id, user_id=user_id, goal=goal_spec, budget=budget,
        session=session_id or f"loop-{loop_id}", policy=policy,
        model_name=model_name, model_provider_id=model_provider_id, evaluator_model=evaluator_model,
        worker_max_iters=worker_max_iters, hitl_enabled=hitl_enabled,
        enable_thinking=enable_thinking, chat_mode=chat_mode,
        emit_event=emit, is_cancelled=is_cancelled, load_ledger=load_ledger, save_ledger=save_ledger,
        poll_steering=poll_steering, project_ctx=project_ctx, chat_id=chat_id,
        automation_run=automation_run, ontology_enabled=ontology_enabled, ontology_runtime=ontology_runtime,
    )
    await loop.open()
    return await loop.close(*await loop.run())

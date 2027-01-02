"""update_plan & wrap_up tools — step-by-step plan checklist for the main agent."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk

from core.foundation.db.threads import run_db
from core.agent.prompt_pool import rendering as prompt_rendering
from core.agent.assembly.tools.definitions import function_tool
from core.agent.tools.results import text_result

logger = logging.getLogger(__name__)
_VALID_STATUSES = ("pending", "in_progress", "completed")


def plan_is_unfinished(plan: Optional[Dict[str, Any]]) -> bool:
    """还有步骤没结算（pending / in_progress）——这才需要交付轮去收尾。"""
    if not isinstance(plan, dict):
        return False
    steps = plan.get("steps") or []
    return bool(steps) and any(
        s.get("status") in ("pending", "in_progress") for s in steps if isinstance(s, dict)
    )


def _parse_plan(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    raw_steps = raw.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return None
    steps: List[Dict[str, str]] = []
    for s in raw_steps:
        if isinstance(s, str):
            s = {"title": s}
        if not isinstance(s, dict):
            return None
        step_title = str(s.get("title") or s.get("step") or "").strip()
        if not step_title:
            return None
        status = str(s.get("status") or "pending").strip().lower()
        steps.append({"title": step_title, "status": status if status in _VALID_STATUSES else "pending"})
    return {"title": str(raw.get("title") or "").strip(), "steps": steps}


def _maybe_json(value: Any) -> Any:
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _as_index(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _indexes(value: Any, total: int, message: str) -> List[int]:
    value = _maybe_json(value)
    if value in (None, "", []):
        return []
    out = [_as_index(v) for v in (value if isinstance(value, (list, tuple)) else [value])]
    if any(i is None or not 1 <= i <= total for i in out):
        raise ValueError(message)
    return out


def _truthy(value: Any) -> bool:
    return value.strip().lower() == "true" if isinstance(value, str) else bool(value)


def _single_in_progress(steps: List[Dict[str, str]]) -> None:
    seen = False
    for step in steps:
        if step["status"] == "in_progress":
            if seen:
                step["status"] = "pending"
            seen = True


def _prepare(prev: Any, tool_args: Any):
    args = _maybe_json(tool_args) if tool_args not in (None, "") else {}
    if not isinstance(args, dict):
        raise ValueError("参数必须是 JSON 对象。")
    return args, _parse_plan(prev)


def apply_plan_update(prev: Optional[Dict[str, Any]], tool_args: Any) -> Dict[str, Any]:
    """Apply an update_plan call onto the previous checklist, returning the full checklist."""
    args, prev_plan = _prepare(prev, tool_args)
    title = str(args.get("title") or "").strip()
    if raw_steps := _maybe_json(args.get("steps")):
        plan = _parse_plan({"title": title, "steps": raw_steps})
        if not plan:
            raise ValueError('steps 必须是非空列表，每项 {"title": "...", "status": "pending|in_progress|completed"}。')
        if not plan["title"] and prev_plan:
            plan["title"] = prev_plan["title"]
        _single_in_progress(plan["steps"])
        return plan

    if not prev_plan:
        raise ValueError("还没有计划：先传 steps 建立完整清单，之后再用 advance / done / start 推进。")
    steps = prev_plan["steps"]
    total = len(steps)
    bad = f"步骤序号不对：done 是序号列表、start 是一个序号，从 1 开始，当前清单共 {total} 步。"
    done = _indexes(args.get("done"), total, bad)
    start = _indexes(args.get("start") or None, total, bad)[:1]

    for i in done:
        steps[i - 1]["status"] = "completed"
    if start:
        for step in steps:
            if step["status"] == "in_progress":
                step["status"] = "pending"
        steps[start[0] - 1]["status"] = "in_progress"
    elif _truthy(args.get("advance")):
        current = next((i for i, s in enumerate(steps) if s["status"] == "in_progress"), None)
        after = 0
        if current is not None:
            steps[current]["status"] = "completed"
            after = current + 1
        order = [*range(after, total), *range(after)]
        nxt = next((i for i in order if steps[i]["status"] == "pending"), None)
        if nxt is not None:
            steps[nxt]["status"] = "in_progress"
    _single_in_progress(steps)
    return {"title": title or prev_plan["title"], "steps": steps}


def apply_wrap_up(prev: Optional[Dict[str, Any]], tool_args: Any) -> Dict[str, Any]:
    """Mark all steps completed except those listed in ``not_done``."""
    args, prev_plan = _prepare(prev, tool_args)
    if not prev_plan:
        raise ValueError("本轮没有计划清单，不用收尾，直接写最终回复。")
    steps = prev_plan["steps"]
    not_done = _indexes(
        args.get("not_done"), len(steps),
        f"not_done 必须是步骤序号列表（从 1 开始，当前清单共 {len(steps)} 步）。",
    )
    for i, step in enumerate(steps, start=1):
        if i not in not_done:
            step["status"] = "completed"
        elif step["status"] == "in_progress":
            step["status"] = "pending"
    return prev_plan


def close_plan_at_turn_end(
    plan: Optional[Dict[str, Any]], *, wrapped_up: bool, job_live: bool,
) -> Optional[Dict[str, Any]]:
    """Auto-close an unfinished checklist at turn end when appropriate, else None."""
    steps = (plan or {}).get("steps") or []
    if wrapped_up or not steps or all(s.get("status") == "completed" for s in steps):
        return None
    if job_live and (any(s.get("status") == "pending" for s in steps) or not any(s.get("status") == "in_progress" for s in steps)):
        return None
    return apply_wrap_up(plan, {})


_APPLY = {"update_plan": apply_plan_update, "wrap_up": apply_wrap_up}


def replay_plan_calls(calls) -> Optional[Dict[str, Any]]:
    """Replay ``(tool_name, args)`` pairs into the resulting checklist, skipping invalid calls."""
    plan = None
    for name, args in calls:
        try:
            plan = _APPLY[name](plan, args)
        except (KeyError, ValueError):
            continue
    return plan


def plan_update_summary(plan: Dict[str, Any]) -> str:
    """One-line model-facing summary of the updated checklist."""
    steps = plan.get("steps") or []
    total = len(steps)
    completed = sum(s.get("status") == "completed" for s in steps)
    if total and completed == total:
        return "计划已全部完成：直接写最终回复，不用再调用 update_plan 或 wrap_up，也不要重复已成功的工具调用。"
    if current := next(((i, s) for i, s in enumerate(steps, start=1) if s.get("status") == "in_progress"), None):
        text = f"计划已更新：第 {current[0]}/{total} 步「{current[1].get('title', '')}」进行中（已完成 {completed}/{total}）。"
        if current[0] < total:
            text += '开始下一步时，把 {"advance": true} 和它的第一个工具调用一起发出。'
        return text
    return f"计划已更新：已完成 {completed}/{total}，当前没有进行中的步骤。"


def register_plan_tools(toolkit: Toolkit, chat_id: str = "") -> None:
    """Register ``update_plan`` and ``wrap_up`` sharing one per-turn checklist state."""
    state: Dict[str, Any] = {"plan": None, "loaded": False}

    async def _load_previous() -> None:
        if state["plan"] is not None or state["loaded"] or not chat_id:
            return
        state["loaded"] = True
        from core.chat.plans.progress import load_plan_progress

        state["plan"] = await run_db(load_plan_progress, chat_id)

    def _run(apply, args, reply) -> ToolChunk:
        try:
            plan = apply(state["plan"], args)
        except ValueError as exc:
            return text_result(f"错误：{exc}")
        state["plan"] = plan
        done = sum(s["status"] == "completed" for s in plan["steps"])
        logger.info("[%s] %d/%d steps completed", apply.__name__, done, len(plan["steps"]))
        return text_result(reply(plan), metadata={"plan": plan})

    async def update_plan(
        steps: list = None,
        title: str = "",
        advance: bool = False,
        done: list = None,
        start: int = 0,
        explanation: str = "",
    ) -> ToolChunk:
        """维护本轮任务的计划清单，给用户看进度；调用不会打断执行。
        永远和本轮另一个工具调用一起并行发出，不要单独调用。
        新建或重写计划传 steps；推进一步传 advance=true；不按顺序用 done / start。

        Args:
            steps (`list`):
                全量步骤列表，每项 {"title": "...", "status": "pending|in_progress|completed"}；只在新建或重写计划时传。
            title (`str`):
                计划标题（可选）。
            advance (`bool`):
                把进行中的步骤标为完成，并开始下一个待办步骤。
            done (`list`):
                要标为完成的步骤序号列表（从 1 开始）。
            start (`int`):
                要开始的步骤序号（从 1 开始）。
            explanation (`str`):
                （可选，兼容旧调用）改动理由，不使用。
        """
        if not steps:
            await _load_previous()
        return _run(apply_plan_update, {"steps": steps, "title": title, "advance": advance, "done": done, "start": start}, plan_update_summary)

    async def wrap_up(not_done: list = None) -> ToolChunk:
        """本轮工作全部做完、写最终回复之前调用一次，给计划清单收尾。
        只在本轮建过计划清单时调用；后台作业还没跑完时不要调用。调用后直接写最终回复，不要再调用任何工具。

        Args:
            not_done (`list`):
                没做完或做不成的步骤序号列表（从 1 开始）；其余步骤都标为完成。没做完的要在最终回复里说明。
        """
        await _load_previous()

        def reply(plan):
            left = [i for i, s in enumerate(plan["steps"], start=1) if s["status"] != "completed"]
            head = "已收尾：计划全部完成。" if not left else (
                f"已收尾：第 {'、'.join(map(str, left))} 步未完成，在最终回复里说明原因。"
            )
            return head + "现在直接写最终回复，不要再调用任何工具。"

        return _run(apply_wrap_up, {"not_done": not_done}, reply)

    toolkit.append(function_tool(update_plan))
    toolkit.append(function_tool(wrap_up))


def build_plan_update_prompt_section() -> str:
    return prompt_rendering.render_kind_segment("plan_tool")

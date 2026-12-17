"""update_plan tool —— 主智能体的分步计划清单。

模型在同一轮里持续维护清单，工具本身不打断执行。模型可以传全量 ``steps``，也可以
只传增量（``advance`` / ``done`` / ``start``）；工具体用 ``apply_plan_update`` 解析出
全量清单，放进结果的 ``metadata["plan"]``，stream_main.py 据此落库并发出
``plan_update`` SSE 事件——解析只发生在工具体这一处，事件载荷和落库形状不变。
"""

from __future__ import annotations
from core.llm.factory.tools.definitions import function_tool
from core.llm import prompt_rendering

import json
import logging
from typing import Any, Dict, List, Optional

from agentscope.tool import Toolkit

# AgentScope 2.0: tool functions must return ToolChunk.
from agentscope.tool._response import ToolChunk
from agentscope.message import TextBlock

logger = logging.getLogger(__name__)

_VALID_STATUSES = ("pending", "in_progress", "completed")


def _parse_plan(raw: Any) -> Optional[Dict[str, Any]]:
    """把 ``{"title", "steps"}`` 规整成全量清单；steps 不完整或非法时返回 None。"""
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
        if status not in _VALID_STATUSES:
            status = "pending"
        steps.append({"title": step_title, "status": status})
    return {"title": str(raw.get("title") or "").strip(), "steps": steps}


def _maybe_json(value: Any) -> Any:
    """供应商可能把参数回成 JSON 字符串：能解析就解析，解析不了原样返回。"""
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
    """1 起始的步骤序号列表；格式不对或越界抛 ``ValueError(message)``。"""
    value = _maybe_json(value)
    if value is None or value == "" or value == []:
        return []
    out = [_as_index(v) for v in (value if isinstance(value, (list, tuple)) else [value])]
    if any(i is None or not 1 <= i <= total for i in out):
        raise ValueError(message)
    return out


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


def _single_in_progress(steps: List[Dict[str, str]]) -> None:
    """至多一个 in_progress：保留第一个，其余退回 pending。"""
    seen = False
    for step in steps:
        if step["status"] == "in_progress":
            if seen:
                step["status"] = "pending"
            seen = True


def _prepare(prev: Any, tool_args: Any):
    """两个 apply 共用的开头：规整参数和上一份清单（清单拷贝一份，可直接改）。"""
    args = _maybe_json(tool_args) if tool_args not in (None, "") else {}
    if not isinstance(args, dict):
        raise ValueError("参数必须是 JSON 对象。")
    prev_plan = _parse_plan(prev)
    if prev_plan:
        prev_plan["steps"] = [dict(s) for s in prev_plan["steps"]]
    return args, prev_plan


def apply_plan_update(prev: Optional[Dict[str, Any]], tool_args: Any) -> Dict[str, Any]:
    """把一次 update_plan 调用作用到上一份清单上，返回新的全量清单。

    返回 ``{"title": str, "steps": [{"title", "status"}]}``。参数非法时抛 ``ValueError``，
    消息是写给模型的一句改法；工具体把它回给模型，重放调用记录时（提醒钩子、
    task_monitor）一律当作"这次调用没有改动清单"跳过。

    - 传了非空 ``steps``：整份替换；``title`` 为空时沿用上一份的标题，增量参数忽略。
    - 否则是增量写法，需要已有清单：先把 ``done`` 里的序号标 completed；再看 ``start``
      （该步进行中，原来进行中且不在 done 里的退回 pending），没有 start 而 ``advance``
      为真时，进行中的步骤标完成、开始其后第一个待办（没有就从头找第一个待办）。
    - 序号从 1 开始，越界算非法。结果至多一个 in_progress。
    """
    args, prev_plan = _prepare(prev, tool_args)
    title = str(args.get("title") or "").strip()
    raw_steps = _maybe_json(args.get("steps"))
    if raw_steps:
        plan = _parse_plan({"title": title, "steps": raw_steps})
        if not plan:
            raise ValueError(
                'steps 必须是非空列表，每项 {"title": "...", "status": "pending|in_progress|completed"}。'
            )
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
        nxt = next((i for i in range(after, total) if steps[i]["status"] == "pending"), None)
        if nxt is None:
            nxt = next((i for i in range(total) if steps[i]["status"] == "pending"), None)
        if nxt is not None:
            steps[nxt]["status"] = "in_progress"
    _single_in_progress(steps)
    return {"title": title or prev_plan["title"], "steps": steps}


def apply_wrap_up(prev: Optional[Dict[str, Any]], tool_args: Any) -> Dict[str, Any]:
    """收尾：``not_done`` 里的步骤保持未完成（进行中的退回待办），其余步骤全部标完成。

    与 ``apply_plan_update`` 一样非法时抛 ``ValueError``；没有清单时也抛（无事可收）。
    """
    args, prev_plan = _prepare(prev, tool_args)
    if not prev_plan:
        raise ValueError("本轮没有计划清单，不用收尾，直接写最终回复。")
    steps = prev_plan["steps"]
    not_done = _indexes(args.get("not_done"), len(steps),
                        f"not_done 必须是步骤序号列表（从 1 开始，当前清单共 {len(steps)} 步）。")
    for i, step in enumerate(steps, start=1):
        if i not in not_done:
            step["status"] = "completed"
        elif step["status"] == "in_progress":
            step["status"] = "pending"
    return prev_plan


def close_plan_at_turn_end(
    plan: Optional[Dict[str, Any]], *, wrapped_up: bool, job_live: bool
) -> Optional[Dict[str, Any]]:
    """回合正常结束、模型已给出最终回答时，替忘了 ``wrap_up`` 的模型收尾；不用收尾返回 None。

    - 模型最后一次计划调用就是 ``wrap_up``：它的 ``not_done`` 是有意留下的，不覆盖。
    - 本会话没有活着的后台作业：回答已经写完，按无 ``not_done`` 的 ``wrap_up`` 全部标完成
      （包括"梳理/输出结论"这类只靠写回答完成、推进不了的步骤）。
    - 还有活着的作业：后面的步骤可能在等它，只收"没有待办、只剩进行中"那一步。
    """
    steps = (plan or {}).get("steps") or []
    if wrapped_up or not steps or all(s.get("status") == "completed" for s in steps):
        return None
    if job_live and (
        any(s.get("status") == "pending" for s in steps)
        or not any(s.get("status") == "in_progress" for s in steps)
    ):
        return None
    return apply_wrap_up(plan, {})


_APPLY = {"update_plan": apply_plan_update, "wrap_up": apply_wrap_up}


def replay_plan_calls(calls) -> Optional[Dict[str, Any]]:
    """把 ``(工具名, 参数)`` 依次重放成当前清单；解析不了的调用跳过，与工具体的处理一致。"""
    plan = None
    for name, args in calls:
        try:
            plan = _APPLY[name](plan, args)
        except (KeyError, ValueError):
            continue
    return plan


def plan_update_summary(plan: Dict[str, Any]) -> str:
    """给模型的一行回执。"""
    steps = plan.get("steps") or []
    total = len(steps)
    completed = sum(s.get("status") == "completed" for s in steps)
    if total and completed == total:
        return "计划已全部完成：直接写最终回复，不用再调用 update_plan 或 wrap_up，也不要重复已成功的工具调用。"
    current = next(
        ((i, s) for i, s in enumerate(steps, start=1) if s.get("status") == "in_progress"), None
    )
    if current:
        text = f"计划已更新：第 {current[0]}/{total} 步「{current[1].get('title', '')}」进行中（已完成 {completed}/{total}）。"
        if current[0] < total:
            text += '开始下一步时，把 {"advance": true} 和它的第一个工具调用一起发出。'
        return text
    return f"计划已更新：已完成 {completed}/{total}，当前没有进行中的步骤。"


def register_plan_update_tool(toolkit: Toolkit, chat_id: str = "") -> None:
    """把 update_plan 与收尾工具 wrap_up 注册进主智能体的工具集（两者共用本轮的清单）。

    工具体是唯一的解析点：解析出的全量清单放进结果 ``metadata["plan"]``，由 stream_main.py
    落库并推给计划栏；工具体自己不写库。toolkit 每轮新建，闭包里的清单只活一轮：本轮
    第一次用增量写法时从库里读一次上一份清单（唤醒轮接着上一轮的清单；普通用户轮在
    admission 时已被清空）。
    """
    state: Dict[str, Any] = {"plan": None, "loaded": False}

    async def _load_previous() -> None:
        """本轮还没有清单时，从库里读一次上一份清单（只读一次）。"""
        if state["plan"] is not None or state["loaded"] or not chat_id:
            return
        state["loaded"] = True
        from core.chat.plan_progress import load_plan_progress  # 读失败时自己记日志、返回 None
        from core.db.threads import run_db

        state["plan"] = await run_db(load_plan_progress, chat_id)

    def _run(apply, args, reply) -> ToolChunk:
        """两个工具共用：解析 → 记下本轮清单 → 回一行文字，并把全量清单放进 metadata。"""
        try:
            plan = apply(state["plan"], args)
        except ValueError as exc:
            return ToolChunk(content=[TextBlock(type="text", text=f"错误：{exc}")])
        state["plan"] = plan
        done = sum(s["status"] == "completed" for s in plan["steps"])
        logger.info("[%s] %d/%d steps completed", apply.__name__, done, len(plan["steps"]))
        return ToolChunk(content=[TextBlock(type="text", text=reply(plan))], metadata={"plan": plan})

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
        args = {"steps": steps, "title": title, "advance": advance, "done": done, "start": start}
        return _run(apply_plan_update, args, plan_update_summary)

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
                f"已收尾：第 {'、'.join(map(str, left))} 步未完成，在最终回复里说明原因。")
            return head + "现在直接写最终回复，不要再调用任何工具。"

        return _run(apply_wrap_up, {"not_done": not_done}, reply)

    toolkit.append(function_tool(update_plan))
    toolkit.append(function_tool(wrap_up))


def build_plan_update_prompt_section() -> str:
    """系统提示词里的计划清单一节（跨轮稳定，对前缀缓存友好）。

    正文的真源是 ``prompts/prompt_text/plan_tool/plan_tool.system.md``，运行时取
    ``plan_tool`` 版本池的激活版本，可在 Config 管理台「任务计划清单」里编辑。
    """

    return prompt_rendering.render_kind_segment("plan_tool")

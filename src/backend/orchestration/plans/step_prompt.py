"""The instruction one plan step's agent receives, and the summary passed on to later steps."""

from __future__ import annotations

import re
from typing import Any, List, Optional, Tuple

_HERE_MARKER_RE = re.compile(r"\{HERE:([^}]*)\}")


def _inject_here_marker(line: str, current_step_id: str) -> str:
    return _HERE_MARKER_RE.sub(
        lambda m: " ← 你正在执行此步" if m.group(1) == current_step_id else "", line
    )


def build_plan_header_lines(plan: Optional[Any]) -> Tuple[List[str], List[str]]:
    """Pre-build goal and roadmap lines that stay constant across steps."""
    goal_lines: List[str] = []
    roadmap_lines: List[str] = []
    if plan is None:
        return goal_lines, roadmap_lines
    plan_title, plan_desc = getattr(plan, "title", "") or "", getattr(plan, "description", "") or ""
    if plan_title or plan_desc:
        goal_lines.append("## 整体计划目标")
        if plan_title:
            goal_lines.append(f"**{plan_title}**")
        if plan_desc:
            goal_lines.append(plan_desc)
        goal_lines.append("")
    if steps_list := list(getattr(plan, "steps", []) or []):
        roadmap_lines.extend(["## 完整步骤路线图", "（仅作上下文，不要替别的步骤干活）"])
        for s in steps_list:
            desc = getattr(s, "description", "") or ""
            if len(desc) > 200:
                desc = desc[:200] + "…"
            line = f"- 步骤{getattr(s, 'step_order', '?')}：**{getattr(s, 'title', '') or ''}**{{HERE:{getattr(s, 'step_id', '')}}}"
            roadmap_lines.append(f"{line}\n  {desc}" if desc else line)
        roadmap_lines.append("")
    return goal_lines, roadmap_lines


def build_step_instruction(
    step,
    previous_summaries: List[str],
    goal_lines: Optional[List[str]] = None,
    roadmap_lines: Optional[List[str]] = None,
    previous_step_outputs: Optional[List[str]] = None,
) -> str:
    parts: List[str] = list(goal_lines or [])
    if roadmap_lines:
        current_id = getattr(step, "step_id", "")
        parts.extend(_inject_here_marker(raw, current_id) for raw in roadmap_lines)
    if previous_step_outputs:
        parts.append("## 前序步骤的实际产出")
        for out in previous_step_outputs:
            parts.extend([out, ""])
    elif previous_summaries:
        parts.append("## 前序步骤结果摘要")
        parts.extend(f"- {s}" for s in previous_summaries)
        parts.append("")
    parts.extend(
        [
            "## 你现在要做的",
            f"**{step.title}**",
            step.description or "请完成上述任务。",
            "\n## 执行要求\n"
            "- 严格聚焦「你正在执行此步」标注的步骤，**不要做后续步骤的工作**——后续步骤会有自己的 agent 接手。\n"
            "- 如果前序步骤已经产出了你需要的东西（例如文件、数据），**直接引用 / 复用**，不要重做。\n"
            "- 每个工具最多调用一次，避免重复调用同一工具。\n"
            "- 如果工具返回的信息已经足够，立即总结结果，不要继续搜索。\n"
            "- 完成后请用1-2句话总结执行结果。",
        ]
    )
    return "\n".join(parts)


def extract_summary(text: str, max_len: int = 200) -> str:
    lines = [l.strip() for l in (text or "").strip().split("\n") if l.strip()]
    if not lines:
        return "已完成"
    summary = lines[-1]
    return summary[:max_len] + "..." if len(summary) > max_len else summary

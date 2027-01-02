"""Render distilled skills as SKILL.md documents."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from core.evolution.cycle.ordering import OrderingConstraint, apply_ordering_constraints

logger = logging.getLogger(__name__)


@dataclass
class SkillChange:
    """What a skill candidate's IR asks for, whichever generator wrote it."""

    tools: List[str] = field(default_factory=list)
    constraints: List[Dict[str, Any]] = field(default_factory=list)
    document: Optional[Dict[str, Any]] = None
    manifest: Optional[Dict[str, Any]] = None
    # Memory ref -> the user it belongs to ("" when the candidate does not say).
    source_memories: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_ir(cls, ir: Optional[Dict[str, Any]]) -> "SkillChange":
        parsed = cls()
        for change in (ir or {}).get("changes") or []:
            if isinstance(seq := change.get("tool_sequence"), list) and seq and not parsed.tools:
                parsed.tools = [str(tool) for tool in seq]
            if isinstance(rules := change.get("ordering_constraints"), list) and rules:
                parsed.constraints = [rule for rule in rules if isinstance(rule, dict)]
            if isinstance(written := change.get("document"), dict) and written.get("content"):
                parsed.document = written
            if isinstance(declared := change.get("manifest"), dict) and declared:
                parsed.manifest = declared
            for item in change.get("source_memories") or []:
                if isinstance(item, dict) and item.get("ref"):
                    parsed.source_memories[str(item["ref"])] = str(item.get("user_id") or "")
        return parsed

    @property
    def rules_only(self) -> bool:
        return not self.tools and bool(self.constraints)

    @property
    def effective_tools(self) -> List[str]:
        """The tools of a skill without a written document, in calling order."""
        return tools_from_constraints(self.constraints) if self.rules_only else self.tools


def skill_label(tools: Sequence[str], *, rules_only: bool = False) -> str:
    """Human- and model-readable skill title."""
    head = " → ".join(tools[:4]) + ("…" if len(tools) > 4 else "")
    return ("工具顺序规则：" if rules_only else "固定调用顺序：") + head


def skill_description(
    tools: Sequence[str], constraints: Sequence[Dict[str, Any]], *, rules_only: bool
) -> str:
    """Single-line frontmatter description."""
    joined = "、".join(f"`{t}`" for t in tools[:6])
    if rules_only:
        return f"当任务用到 {joined} 时，按已验证的先后顺序约束安排调用次序（{len(constraints)} 条约束，来自历史成功执行）。"
    return f"当任务需要 {joined} 且执行顺序会影响结果时使用；按 {' → '.join(tools)} 的顺序调用。"


def rules_consistent_with(
    constraints: Sequence[Dict[str, Any]], tools: Sequence[str]
) -> List[Dict[str, Any]]:
    """Drop rules whose direction contradicts the skill's own step list."""
    if not tools:
        return list(constraints)
    position = {tool: i for i, tool in enumerate(tools)}
    kept: List[Dict[str, Any]] = []
    for rule in constraints:
        before, after = rule.get("before"), rule.get("after")
        if before in position and after in position and position[before] > position[after]:
            logger.info(
                "[activation] rule %s<%s omitted: contradicts this skill's own order", before, after
            )
            continue
        kept.append(rule)
    return kept


def ordering_rules_section(constraints: Sequence[Dict[str, Any]]) -> str:
    """Render learned ordering constraints into SKILL.md markdown."""
    shippable = [r for r in constraints if not (r.get("contradicted_in") or [])]
    withheld = [r for r in constraints if (r.get("contradicted_in") or [])]
    lines: List[str] = []
    if shippable:
        lines += [
            "",
            "## 顺序约束（可迁移）",
            "",
            "下列约束在历史成功执行中无反例，适用于本技能覆盖的工具：",
            "",
        ]
        for r in shippable:
            validated = [str(x) for x in (r.get("validated_in") or [])]
            suffix = f"——已在 {'、'.join(validated)} 类任务中验证" if validated else ""
            lines.append(
                f"- 先 `{r.get('before')}` 再 `{r.get('after')}`{suffix}（证据 {r.get('support', 0)} 条）"
            )
    if withheld:
        lines += [
            "",
            "## 已扣留的上下文相关约束",
            "",
            f"另有 {len(withheld)} 条约束在部分任务类型中被证据推翻，因此**不在本技能中给出**——它们只在特定任务类型下成立，由运行时按任务类型判定后注入，不交由模型自行取舍。",
        ]
        for r in withheld:
            lines.append(
                f"- （已扣留）`{r.get('before')}` / `{r.get('after')}`："
                f"在 {'、'.join(str(x) for x in (r.get('validated_in') or []))} 成立，"
                f"在 {'、'.join(str(x) for x in (r.get('contradicted_in') or []))} 被推翻"
            )
    return "\n".join(lines)


def skill_markdown(
    *,
    skill_id: str,
    label: str,
    description: str,
    tools: Sequence[str],
    evidence: int,
    constraints: Sequence[Dict[str, Any]] = (),
    rationale: str = "",
    rules_only: bool = False,
) -> str:
    """Render the complete SKILL.md document for a distilled skill."""
    excluded = sorted(
        {str(n) for r in constraints for n in (r.get("contradicted_in") or []) if str(n)}
    )
    covered = sorted(
        {
            str(n)
            for r in constraints
            for n in (r.get("validated_in") or [])
            if str(n) and str(n) not in excluded
        }
    )
    scope_block = ""
    if excluded:
        scope_block = (
            "## 不适用范围（先读这一段）\n\n"
            f"**本技能不适用于以下任务类型：{'、'.join(excluded)}。**"
            "在这些场景中，本技能给出的顺序已被历史证据推翻——遇到它们请完全忽略本技能，按任务本身的依赖关系自行规划。\n\n"
            + (f"本技能仅适用于：{'、'.join(covered)}。\n\n" if covered else "")
        )
    if rules_only:
        body_head = (
            scope_block
            + "## 适用条件\n\n当任务用到下列工具、且它们的先后顺序会影响结果时，按「顺序约束」小节排序。\n\n## 涉及工具\n\n"
            + "\n".join(f"- `{tool}`" for tool in tools)
        )
    else:
        body_head = (
            scope_block
            + "## 适用条件\n\n当任务需要按固定顺序完成下列工具调用时使用本技能。\n\n## 步骤\n\n"
            + "\n".join(f"{i}. `{tool}`" for i, tool in enumerate(tools, start=1))
        )
    shown_rules = constraints if rules_only else rules_consistent_with(constraints, tools)
    provenance = f"本技能由能力进化流水线从 {evidence} 条历史执行证据中沉淀而成，非人工撰写。"
    if rationale:
        provenance += f"\n\n沉淀依据：{rationale}"
    return f"""---
name: {skill_id}
display_name: {label}
description: {description}
---

# {label}

{description}

{body_head}
{ordering_rules_section(shown_rules)}

## 来源

{provenance}
"""


def body_of(rendered: str) -> str:
    """Extract the body of a rendered SKILL.md without frontmatter, heading, or provenance."""
    text = rendered or ""
    if text.startswith("---"):
        if (end := text.find("\n---", 3)) != -1:
            text = text[end + 4 :]
    if (marker := text.find("## ")) != -1:
        text = text[marker:]
    if (source := text.find("\n## 来源")) != -1:
        text = text[:source]
    return text.strip()


def tools_from_constraints(constraints: Sequence[Dict[str, Any]]) -> List[str]:
    """Order the tools mentioned in ``constraints`` consistently with those rules."""
    tools = list(
        dict.fromkeys(
            name for r in constraints for k in ("before", "after") if (name := str(r.get(k) or ""))
        )
    )
    if not tools:
        return []
    parsed = [
        OrderingConstraint(
            before=str(r.get("before") or ""),
            after=str(r.get("after") or ""),
            support=int(r.get("support") or 0),
            contexts=int(r.get("contexts") or 0),
            validated_in=tuple(r.get("validated_in") or ()),
        )
        for r in constraints
        if r.get("before") and r.get("after")
    ]
    return apply_ordering_constraints(tools, parsed)

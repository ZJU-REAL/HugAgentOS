"""The text of a model-written skill: its prompt, how a reply is read, checked and rendered."""
from __future__ import annotations
import re
from typing import TYPE_CHECKING, Any, List, Sequence, Tuple
from core.evolution.constants import REJECT_CODE_BLOCK, REJECT_EMPTY

if TYPE_CHECKING:
    from core.evolution.drafting.skill import SkillBrief

_MAX_BODY_CHARS = 4000
_MIN_BODY_CHARS = 120

_CODE_FENCE = re.compile(r"```(?:\w+)?\s*\n", re.MULTILINE)
_URL = re.compile(r"https?://", re.IGNORECASE)
_FRONTMATTER_NAME = re.compile(r"^[a-z0-9_-]+$")
_TOOL_MENTION = re.compile(r"`([A-Za-z_][A-Za-z0-9_.-]*)`")

_REJECT_NO_FRONTMATTER = "missing_frontmatter"
_REJECT_BAD_NAME = "invalid_skill_id"
_REJECT_UNKNOWN_TOOL = "tool_not_in_evidence"
_REJECT_EXTERNAL_URL = "contains_external_url"
_REJECT_TOO_LONG = "body_too_long"
_REJECT_TOO_SHORT = "body_too_short"
_REJECT_NO_SCOPE = "missing_scope_section"
_REJECT_NO_CHECKPOINTS = "missing_checkpoints"

_DRAFT_PROMPT = """你在为一个 AI 助手撰写一份「技能文档」(SKILL.md)。这份文档会被模型在遇到同类任务时读取并遵照执行。

# 你拿到的证据

## 用户实际提出过的请求（{objective_count} 条）
{objectives}

## 成功执行时用过的工具
{tools}

## 成功的调用顺序
{sequences}

## 失败的执行（这些是最宝贵的部分，说明坑在哪）
{failures}

## 已验证的顺序约束
{constraints}

## 这些任务里沉淀下来的做法/口径
{procedures}

# 硬性要求（违反任何一条，文档会被机器校验打回）

1. **只能引用上面「成功执行时用过的工具」里出现过的工具名**，一个都不能新增、不能猜。
2. **开头第一段必须是「## 不适用范围」**，写明本技能不适用于哪些场景。{exclusion_hint}
3. 必须有「## 适用条件」，写清楚**遇到什么样的请求才该用本技能**——要具体到能和别的任务区分开，不能写"当需要用到这些工具时"这种同义反复。
4. 必须有「## 步骤」，每一步都要写清楚：做什么、**关键参数怎么给**、**怎么判断这一步做对了**（检查点）。
5. 必须有「## 常见失败与处理」，基于上面的失败证据写。
6. **禁止**出现任何代码块（``` 包裹的内容）、禁止出现外部链接（http/https）。
7. 全文不超过 {max_chars} 字符。
8. 用中文撰写，语气是给同事写操作手册，不要写"本技能由AI生成"之类的话。

{retry_hint}

# 输出格式

严格按下面结构输出，不要加任何额外说明，不要用代码块包裹整篇文档：

DISPLAY_NAME: <一行技能名，≤20字，说明这个技能干什么>
DESCRIPTION: <一行描述，≤80字，说明什么时候该用它——模型只看这一行决定要不要打开本技能>
BODY:
## 不适用范围
...
## 适用条件
...
## 步骤
...
## 常见失败与处理
...
"""


def format_list(items: Sequence[Any], empty: str = "（无）") -> str:
    if not items:
        return empty
    lines = []
    for item in items:
        if isinstance(item, (list, tuple)):
            lines.append("- " + " → ".join(str(x) for x in item))
        elif isinstance(item, dict):
            lines.append("- " + "；".join(f"{k}: {v}" for k, v in item.items() if v))
        else:
            lines.append(f"- {item}")
    return "\n".join(lines)


def build_prompt(brief: SkillBrief, violations: Sequence[str]) -> str:
    exclusion_hint = (
        f"证据显示本技能在以下任务类型中被推翻，必须写进不适用范围：{'、'.join(brief.excluded_task_types)}。"
        if brief.excluded_task_types
        else "如果证据没有显示明确的排除场景，就写明本技能只适用于「适用条件」描述的场景，其余场景请忽略本技能。"
    )
    retry_hint = ""
    if violations:
        retry_hint = (
            "# 上一版被打回的原因（必须修正）\n"
            + "\n".join(f"- {v}" for v in violations)
            + "\n"
        )
    return _DRAFT_PROMPT.format(
        objective_count=len(brief.objectives),
        objectives=format_list(brief.objectives[:10]),
        tools=format_list([f"`{t}`" for t in brief.tools]),
        sequences=format_list(brief.successful_sequences[:6]),
        failures=format_list(brief.failures[:6]),
        constraints=format_list(
            [
                f"先 {c.get('before')} 再 {c.get('after')}"
                + (
                    f"（在 {'、'.join(str(x) for x in (c.get('validated_in') or []))} 中验证）"
                    if c.get("validated_in")
                    else ""
                )
                for c in brief.ordering_constraints
                if not (c.get("contradicted_in") or [])
            ]
        ),
        procedures=format_list(
            [
                p.get("rule", "") + (f"（原因：{p['why']}）" if p.get("why") else "")
                for p in brief.procedures[:10]
            ]
        ),
        exclusion_hint=exclusion_hint,
        max_chars=_MAX_BODY_CHARS,
        retry_hint=retry_hint,
    )


def parse_draft(raw: str) -> Tuple[str, str, str]:
    """``(display_name, description, body)`` from the model's reply."""
    display_name = ""
    description = ""
    body = ""
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.split("\n")
        text = "\n".join(lines[1:])
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]

    body_marker = re.search(r"^BODY:\s*$", text, re.MULTILINE)
    head = text[: body_marker.start()] if body_marker else text
    if body_marker:
        body = text[body_marker.end() :].strip()

    for line in head.splitlines():
        if line.upper().startswith("DISPLAY_NAME:"):
            display_name = line.split(":", 1)[1].strip()
        elif line.upper().startswith("DESCRIPTION:"):
            description = line.split(":", 1)[1].strip()
    return display_name, description, body


def validate_draft(
    *,
    skill_id: str,
    display_name: str,
    description: str,
    body: str,
    allowed_tools: Sequence[str],
) -> List[str]:
    """Every constraint the prompt states, checked. Returns violations."""
    violations: List[str] = []

    if not body.strip():
        return [REJECT_EMPTY]
    if not display_name.strip() or not description.strip():
        violations.append(_REJECT_NO_FRONTMATTER)
    if not _FRONTMATTER_NAME.match(skill_id or ""):
        # The loader treats ``name`` as the id and rejects anything outside
        # ``[a-z0-9_-]``: the skill would still be listed but load as nothing.
        violations.append(_REJECT_BAD_NAME)

    if _CODE_FENCE.search(body):
        violations.append(REJECT_CODE_BLOCK)
    if _URL.search(body):
        violations.append(_REJECT_EXTERNAL_URL)
    if len(body) > _MAX_BODY_CHARS:
        violations.append(_REJECT_TOO_LONG)
    if len(body) < _MIN_BODY_CHARS:
        violations.append(_REJECT_TOO_SHORT)

    if "## 不适用范围" not in body:
        violations.append(_REJECT_NO_SCOPE)
    else:
        # The exclusion has to precede anything the model could copy.
        scope_at = body.index("## 不适用范围")
        if re.search(r"^## ", body[:scope_at], re.MULTILINE):
            violations.append(_REJECT_NO_SCOPE)
    if "## 常见失败与处理" not in body and "## 步骤" not in body:
        violations.append(_REJECT_NO_CHECKPOINTS)

    allowed = {str(t) for t in allowed_tools}
    mentioned = set(_TOOL_MENTION.findall(body))
    # Only identifiers that look like tool names are checked: prose in backticks
    # (a field name, a value) must not be mistaken for a tool grant, and a real
    # tool name always appears verbatim in the evidence.
    unknown = sorted(
        name
        for name in mentioned
        if name not in allowed and "_" in name and name.islower()
    )
    if unknown:
        violations.append(f"{_REJECT_UNKNOWN_TOOL}: {unknown}")

    return violations


def render_skill_markdown(
    *,
    skill_id: str,
    display_name: str,
    description: str,
    body: str,
    support: int,
    rationale: str = "",
) -> str:
    """Wrap a validated body in the frontmatter the loader requires.

    ``name`` is the skill **id**; a human label there would be unparseable.
    """
    provenance = (
        f"本技能由能力进化流水线从 {support} 条历史执行证据中沉淀而成，经机器校验后由人工批准。"
    )
    if rationale:
        provenance += f"\n\n沉淀依据：{rationale}"
    return f"""---
name: {skill_id}
display_name: {display_name}
description: {description}
---

# {display_name}

{description}

{body.strip()}

## 来源

{provenance}
"""

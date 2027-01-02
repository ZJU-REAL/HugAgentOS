"""The skills the user picked for a turn: their ontology workflows, and the hint to load them."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional, Tuple

import core.agent.turn.answer_review.evidence as ontology_evidence
from core.agent.context.items import text_context_row
from core.agent.turn.state import MainTurn
from core.capabilities.skills.loading import loader_factory
from core.capabilities.skills.store.index import model_facing_directory
from core.foundation.harness.constants import KIND_REMINDER, POLICY_HEAD_TAIL
from core.ontology.enforcement import runtime_pack, runtime_policy

logger = logging.getLogger(__name__)


def extract_skill_id_from_path(path: str) -> str:
    """Extract skill_id from a SKILL.md path (convention: .../skills/<skill_id>/SKILL.md)."""
    norm = path.replace("\\", "/").strip().strip('"').strip("'")
    parts = [p for p in norm.split("/") if p]
    return parts[-2] if len(parts) >= 2 and parts[-1].upper() == "SKILL.MD" else ""


def explicit_skill_ids_from_context(context: Dict[str, Any]) -> List[str]:
    skill_ids: List[str] = []
    single = context.get("skill_id")
    if single:
        skill_ids.append(str(single))
    multi = context.get("skill_ids")
    if isinstance(multi, list):
        skill_ids.extend(str(item) for item in multi if item)
    return list(dict.fromkeys(skill_ids))


async def activate_selected_skills(turn: MainTurn) -> None:
    """Open the ontology workflows of the skills the user picked for this turn."""
    runtime = turn.bind_ontology_runtime()
    for skill_id in explicit_skill_ids_from_context(turn.context):
        await asyncio.to_thread(
            runtime_policy.resolve_runtime_asset_tags,
            runtime=runtime,
            kind="skill",
            asset_id=skill_id,
            user_id=str(turn.context.get("user_id", "") or ""),
        )
        activations = runtime_pack.activate_runtime_for_asset(
            runtime, kind="skill", asset_id=skill_id
        )
        if activations:
            await asyncio.to_thread(
                ontology_evidence.record_ontology_activations, activations, runtime, turn.context
            )


async def add_selected_skill_hint(turn: MainTurn) -> None:
    """Tell the model which capabilities the user selected for this turn.

    Built after assembly: a desktop run fetches a selected cloud skill (or
    freezes a switched-off one the user picked) while the agent is assembled,
    so only the run's frozen loader knows its directory. The global loader is
    tried first so a skill it lists keeps its published path.
    """
    loaders = [loader_factory.get_skill_loader()]
    prepared = getattr(turn.agent, "_jx_prepared_capabilities", None)
    if prepared is not None:
        try:
            loaders.append(await asyncio.to_thread(prepared.skill_loader))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[skill_inject] run skill loader unavailable: %s", exc)
    skill_msg = await asyncio.to_thread(build_skill_injection, turn.context, loaders=loaders)
    if skill_msg and turn.session_messages:
        turn.session_messages.insert(-1, skill_msg)
        logger.info(
            "[skill_inject] injected skill instructions for '%s'", turn.context.get("skill_id")
        )


def _skill_load_entries(skill_ids: List[str], loaders: List[Any]) -> Tuple[List[str], List[str]]:
    """Return SKILL.md load lines and the ids no loader could provide.

    Loaders are tried in order, each listed only while some id is still
    unresolved. The global loader comes first, so a skill it already lists
    keeps its published path; a desktop run's frozen loader then fills in what
    the catalog cannot list (cloud skills fetched during agent assembly, or a
    switched-off skill selected for this turn).
    """
    dirs: Dict[str, str] = {}
    for loader in loaders:
        pending = [sid for sid in skill_ids if sid not in dirs]
        if not pending:
            break
        try:
            known = loader.load_all_metadata() or {}
        except Exception as exc:  # noqa: BLE001
            logger.error("[skill_inject] failed to list skills: %s", exc)
            continue
        for sid in pending:
            if sid not in known:
                continue
            try:
                skill_dir = model_facing_directory(loader, sid)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[skill_inject] skill_id=%s has no usable dir: %s", sid, exc)
                continue
            if skill_dir:
                dirs[sid] = skill_dir
    entries: List[str] = []
    missing: List[str] = []
    for sid in skill_ids:
        if sid not in dirs:
            logger.warning("[skill_inject] skill_id=%s not found", sid)
            missing.append(sid)
            continue
        entries.append(f'- 「{sid}」：view_text_file(file_path="{dirs[sid]}/SKILL.md")')
    return entries, missing


def _skill_sections(
    context: Dict[str, Any], skill_ids: List[str], loaders: Optional[List[Any]]
) -> Tuple[List[str], bool]:
    """What to read for the invoked skills, and whether the picked skill cannot be loaded."""
    if not skill_ids:
        return [], False
    skill_id = str(context.get("skill_id") or "")
    try:
        if loaders is None:
            loaders = [loader_factory.get_skill_loader()]
        entries, missing = _skill_load_entries(skill_ids, loaders)
    except Exception as e:  # noqa: BLE001
        logger.error("[skill_inject] failed to load skills %s: %s", skill_ids, e)
        return [], False
    sections: List[str] = []
    if entries:
        sections.append("技能（使用技能时先读取对应说明文件）：\n" + "\n".join(entries))
    if skill_id in missing:
        # Without this the model sees only the user's words ("这个技能呢")
        # and cannot tell which skill the chip referred to.
        sections.append(
            f"技能「{context.get('skill_name') or skill_id}」（{skill_id}）：本轮无法加载"
            "（可能未启用、尚未准备完成或已被移除）。请直接告诉用户该技能当前不可用，"
            "建议到能力中心检查后重试；不要让用户重新说明是哪个技能，也不要换用其他技能冒充。"
        )
    return sections, skill_id in missing


def _mcp_section(context: Dict[str, Any], count: int) -> str:
    """Announce the invoked MCP servers; their tools are already in the toolset."""
    connector_id = str(context.get("connector_id") or "")
    if connector_id:
        return (
            f"MCP 工具：连接器「{context.get('connector_name') or connector_id}」已被用户显式选择。"
            "请优先按需使用该连接器完成相关任务，"
            "也不得用其他工具冒充该连接器的结果。"
        )
    if plugin_name := context.get("plugin_name"):
        return (
            f"MCP 工具：插件「{plugin_name}」的 {count} 个 MCP 服务已就绪。"
            "请优先按需使用该插件的 MCP 工具或技能，"
            "使用技能时先读取对应说明文件。"
        )
    return (
        f"MCP 工具：本轮显式激活的 {count} 个 MCP 连接器服务已就绪，"
        "可直接按需调用（无需加载文件），请优先使用它们完成相关任务。"
    )


def _invocation_header(context: Dict[str, Any], *, skill_unavailable: bool) -> str:
    plugin_name = context.get("plugin_name")
    connector_name = context.get("connector_name")
    skill_id = str(context.get("skill_id") or "")
    skill = context.get("skill_name") or skill_id
    if plugin_name and connector_name:
        return (
            f"用户已显式调用插件「{plugin_name}」并选择连接器「{connector_name}」，"
            "请优先采用这些能力："
        )
    if plugin_name:
        return f"用户已显式调用插件「{plugin_name}」，请优先按需采用以下能力："
    if connector_name:
        return f"用户已显式选择连接器「{connector_name}」，请优先采用其能力："
    if skill_id and skill_unavailable:
        return f"用户已显式选择技能「{skill}」："
    if skill_id:
        return f"用户已显式调用技能「{skill}」，请优先采用该技能，使用前读取其 SKILL.md："
    return "用户已显式指定使用以下能力，请优先采用："


def build_skill_injection(
    context: Dict[str, Any],
    *,
    loaders: Optional[List[Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Build the user-role hint for explicitly invoked skills and MCP servers, or None.

    ``skill_id`` is a slash-command selection; ``skill_ids`` and ``mcp_ids`` come from
    an explicitly referenced plugin or connector. The hint guides the model toward the
    selection without forcing tool_choice or rejecting a reply without tool usage.
    """
    skill_ids = explicit_skill_ids_from_context(context)
    mcp_count = sum(1 for m in (context.get("mcp_ids") or []) if m)
    sections, skill_unavailable = _skill_sections(context, skill_ids, loaders)
    if mcp_count:
        sections.append(_mcp_section(context, mcp_count))
    if not sections:
        return None

    # 极速模式警示：被呼唤技能的 SKILL.md 往往指示 Bash/沙箱/文件工具流程，
    # 而极速模式不装配这些工具。若不在呼唤点明说，模型会照着技能说明发起
    # 不存在的工具调用（实测会卡死在参数流上）。
    if str(context.get("chat_mode", "") or "").lower() == "turbo" and skill_ids:
        sections.append(
            "注意：当前为极速模式，没有 Bash、沙箱、文件读写和文档生成工具。"
            "技能说明中涉及这些工具的步骤一律不可执行，也不要尝试调用——"
            "读取 SKILL.md 后，只输出你能以纯文本交付的部分（结构、正文、模板等），"
            "并在结尾建议用户切换到「快速模式」或「思考模式」完整执行该技能。"
        )

    header = _invocation_header(context, skill_unavailable=skill_unavailable)
    return text_context_row(
        f"<explicit_invocation>\n{header}\n" + "\n\n".join(sections) + "\n</explicit_invocation>",
        item_id="harness:explicit_invocation",
        kind=KIND_REMINDER,
        origin="harness:explicit_invocation",
        trust="system",
        created_seq=0,
        priority=900,
        token_budget=8_000,
        truncation_policy=POLICY_HEAD_TAIL,
    )

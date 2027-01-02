"""Phase 1 of plan mode: an agent turns a task description into a structured plan.

Phase 2 (running the approved steps) is ``orchestration.plans.execution``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from contextlib import aclosing
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from core.agent.assembly import AgentRequest, create_agent_executor
from core.agent.constants import SESSION_CONTEXT_META_KEY
from core.agent.context.items import make_text_context_item, session_context_metadata
from core.agent.loop.streaming.streaming_agent import StreamingAgent
from core.agent.mcp.cleanup import close_clients
from core.agent.prompt_pool import rendering as prompt_rendering_module
from core.foundation.config.constants import DEFAULT_CHAT_MODEL_ALIAS
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.harness.constants import (
    KIND_ATTACHMENT,
    KIND_SYSTEM_RULE,
    POLICY_HEAD_TAIL,
    POLICY_NEVER,
)
from core.foundation.infra.time import utc_now
from orchestration.plans.plugin_visibility import (
    all_plugin_component_ids as _all_plugin_component_ids,
)
from orchestration.plans.plugin_visibility import load_enabled_plugins as _load_enabled_plugins
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_PROMPT_PATH = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "prompts",
    "prompt_text",
    "plan_mode",
    "plan_mode.system.md",
)


def _collect_valid_tool_names(enabled_mcp_ids: Optional[List[str]] = None) -> Optional[set]:
    if enabled_mcp_ids is None:
        return None
    valid = set(enabled_mcp_ids)
    try:
        from core.capabilities.mcp.configured_servers import McpServerConfigService

        all_servers = McpServerConfigService.get_instance().get_all_servers()
        for sid in enabled_mcp_ids:
            for tool in all_servers.get(sid, {}).get("tools_json", []) or []:
                if isinstance(tool, dict) and tool.get("name"):
                    valid.add(tool["name"])
    except Exception:
        pass
    return valid


def _load_visible_agents(
    db: Session,
    user_id: str,
    enabled_agent_ids: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    try:
        from core.capabilities.agents.edition import UserAgentService

        agents = [
            a for a in UserAgentService(db).list_for_user(user_id) if a.get("is_enabled", True)
        ]
        if enabled_agent_ids is not None:
            id_set = set(enabled_agent_ids)
            agents = [a for a in agents if a.get("agent_id") in id_set]
        return agents
    except Exception as exc:
        logger.warning("Failed to load visible agents: %s", exc)
        return []


def _resolve_plugin_capabilities(
    db: Session,
    user_id: str,
    enabled_skill_ids: Optional[List[str]],
    enabled_mcp_ids: Optional[List[str]],
) -> Tuple[Optional[List[str]], Optional[List[str]], List[Dict[str, Any]]]:
    """Merge the user's enabled plugin components into enabled skill/MCP sets."""
    try:
        from core.capabilities.catalog.resolver import resolve_all_runtime_enabled

        r_skills, _r_agents, r_mcps = resolve_all_runtime_enabled(db, user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("plan: resolve_all_runtime_enabled failed: %s", exc)
        r_skills, r_mcps = None, None

    plug_skill_all, plug_mcp_all = _all_plugin_component_ids(db, user_id)
    enabled_plug_skills = plug_skill_all & set(r_skills or [])
    enabled_plug_mcps = plug_mcp_all & set(r_mcps or [])

    def _merge(passed: Optional[List[str]], extra: set) -> Optional[List[str]]:
        if passed is None:
            return None
        return sorted(set(passed) | extra) if extra else list(passed)

    return (
        _merge(enabled_skill_ids, enabled_plug_skills),
        _merge(enabled_mcp_ids, enabled_plug_mcps),
        _load_enabled_plugins(db, user_id, enabled_plug_skills, enabled_plug_mcps),
    )


def _load_plan_prompt(available_tools_desc: str = "（暂无工具信息）") -> str:
    """Load plan-mode system prompt: active DB version -> filesystem -> fallback."""
    template: Optional[str] = None
    try:
        rendered = prompt_rendering_module.render_active_prompt("plan_mode")
        if rendered and rendered.strip():
            template = rendered
    except Exception as exc:
        logger.debug("plan_mode: prompt_version_service miss (%s)", exc)

    if template is None:
        try:
            with open(os.path.normpath(_PROMPT_PATH), "r", encoding="utf-8") as f:
                template = f.read()
        except Exception as exc:
            logger.warning("Failed to load plan prompt: %s", exc)
            return (
                "你是一个任务分解助手。请将用户的任务分解为可执行步骤，"
                '输出严格JSON格式：{"title": "...", "description": "...", '
                '"steps": [{"title": "...", "description": "...", "expected_tools": [...]}]}'
            )
    return template.replace("{available_tools}", available_tools_desc)


def _build_tools_description(
    enabled_mcp_ids: Optional[List[str]] = None,
    enabled_skill_ids: Optional[List[str]] = None,
    visible_agents: Optional[List[Dict[str, Any]]] = None,
    plugins: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Build grouped description of available MCP tools, skills, sub-agents, and plugins."""
    tool_lines: List[str] = []
    skill_lines: List[str] = []
    agent_lines: List[str] = []
    plugin_lines: List[str] = []

    try:
        from core.capabilities.mcp.configured_servers import McpServerConfigService

        mcp_filter = set(enabled_mcp_ids) if enabled_mcp_ids is not None else None
        for sid, s in McpServerConfigService.get_instance().get_all_servers().items():
            if mcp_filter is not None and sid not in mcp_filter:
                continue
            tool_names = [
                t.get("name", "") for t in (s.get("tools_json") or []) if isinstance(t, dict)
            ]
            tool_lines.append(
                f"- **{s.get('display_name', sid)}** ({sid}): {s.get('description', '')}"
            )
            if tool_names:
                tool_lines.append(f"  具体工具函数: {', '.join(tool_names)}")
    except Exception as exc:
        logger.warning("Failed to load MCP tools: %s", exc)

    try:
        from core.capabilities.skills.loading.loader_factory import get_skill_loader

        skill_filter = set(enabled_skill_ids) if enabled_skill_ids is not None else None
        for skill_id, meta in get_skill_loader().load_all_metadata().items():
            if skill_filter is not None and skill_id not in skill_filter:
                continue
            name = (
                meta.get("name", skill_id)
                if isinstance(meta, dict)
                else getattr(meta, "name", skill_id)
            )
            desc = (
                meta.get("description", "")
                if isinstance(meta, dict)
                else getattr(meta, "description", "")
            )
            skill_lines.append(f"- **{name}** (id: {skill_id}): {desc}")
    except Exception as exc:
        logger.warning("Failed to load skills: %s", exc)

    if visible_agents:
        from core.agent.subagents.prompts import get_tools_desc

        for a in visible_agents:
            aid = a.get("agent_id", "")
            agent_lines.append(
                f"- **{a.get('name', aid)}** (id: {aid}): {a.get('description', '')}（可用工具: {get_tools_desc(a)}）"
            )

    for p in plugins or []:
        parts = []
        if p.get("skill_ids"):
            parts.append(f"技能 {', '.join(p['skill_ids'])}（填 expected_skills）")
        if p.get("mcp_ids"):
            parts.append(f"MCP {', '.join(p['mcp_ids'])}（填 expected_tools）")
        plugin_lines.append(
            f"- **{p.get('name', '')}**：{p.get('description', '')}\n  打包能力：{'；'.join(parts) if parts else '无可用组件'}"
        )

    sections = [
        f"{heading}\n" + "\n".join(lines)
        for heading, lines in (
            ("### MCP 工具（填入 expected_tools 字段）", tool_lines),
            ("### 技能（填入 expected_skills 字段）", skill_lines),
            ("### 子智能体（填入 expected_agents 字段）", agent_lines),
            (
                "### 插件（能力包，其打包的技能填 expected_skills、MCP 填 expected_tools）",
                plugin_lines,
            ),
        )
        if lines
    ]
    return "\n\n".join(sections) if sections else "（当前无可用工具或技能）"


async def _prepare_history(
    session_messages: List[Dict[str, Any]], model_name: str
) -> List[Dict[str, Any]]:
    del model_name
    return list(session_messages or [])


def _build_plan_generation_messages(
    system_prompt: str,
    task_description: str,
    file_context: str = "",
) -> List[Dict[str, Any]]:
    """Keep plan policy, attachments, and user task as distinct IR candidates."""
    plan_rule = make_text_context_item(
        system_prompt,
        item_id="plan:generation:system_rule",
        kind=KIND_SYSTEM_RULE,
        origin="harness:plan_generation",
        trust="system",
        created_seq=0,
        priority=950,
        token_budget=16_000,
        truncation_policy=POLICY_NEVER,
    )
    messages: List[Dict[str, Any]] = [
        {
            "role": "user",
            "content": system_prompt,
            SESSION_CONTEXT_META_KEY: session_context_metadata(plan_rule),
        }
    ]
    if file_context:
        file_item = make_text_context_item(
            file_context,
            item_id="plan:generation:attachments",
            kind=KIND_ATTACHMENT,
            origin="user:uploaded_files",
            trust="user",
            created_seq=0,
            priority=650,
            token_budget=8_000,
            truncation_policy=POLICY_HEAD_TAIL,
        )
        messages.append(
            {
                "role": "user",
                "content": file_context,
                SESSION_CONTEXT_META_KEY: session_context_metadata(file_item),
            }
        )
    messages.append({"role": "user", "content": f"用户任务：{task_description}"})
    return messages


def _build_file_context(uploaded_files: List[Dict[str, Any]]) -> str:
    from core.agent.context.additions.file_context import build_file_context as build_handle_context

    return build_handle_context(uploaded_files)


def _generation_inputs(
    db: Session,
    user_id: str,
    task: str,
    chat_id: Optional[str],
    enabled_agent_ids: Optional[List[str]],
    enabled_skill_ids: Optional[List[str]],
    enabled_mcp_ids: Optional[List[str]],
):
    from core.ontology.enforcement.runtime_policy import build_user_ontology_runtime
    from core.workspace.projects.edition import build_project_ctx_from_chat_id

    visible_agents = _load_visible_agents(db, user_id, enabled_agent_ids)
    skills, mcps, plugins = _resolve_plugin_capabilities(
        db, user_id, enabled_skill_ids, enabled_mcp_ids
    )
    return (
        visible_agents,
        skills,
        mcps,
        plugins,
        build_project_ctx_from_chat_id(db, chat_id),
        build_user_ontology_runtime(user_id=user_id, task=task, db=db),
    )


async def astream_generate_plan(
    task_description: str,
    user_id: str,
    model_name: str = DEFAULT_CHAT_MODEL_ALIAS,
    model_provider_id: Optional[str] = None,
    enabled_mcp_ids: Optional[List[str]] = None,
    enabled_skill_ids: Optional[List[str]] = None,
    enabled_kb_ids: Optional[List[str]] = None,
    enabled_agent_ids: Optional[List[str]] = None,
    session_messages: Optional[List[Dict[str, Any]]] = None,
    uploaded_files: Optional[List[Dict[str, Any]]] = None,
    chat_id: Optional[str] = None,
) -> AsyncIterator[Dict[str, Any]]:
    """Phase 1: Generate a structured plan from a task description."""
    (
        visible_agents,
        enabled_skill_ids,
        enabled_mcp_ids,
        plugins,
        _project_ctx,
        (ontology_enabled, ontology_runtime),
    ) = await run_in_session(
        _generation_inputs,
        user_id,
        task_description,
        chat_id,
        enabled_agent_ids,
        enabled_skill_ids,
        enabled_mcp_ids,
    )

    tools_desc = await run_db(
        _build_tools_description, enabled_mcp_ids, enabled_skill_ids, visible_agents, plugins
    )
    system_prompt = await run_db(_load_plan_prompt, tools_desc)

    try:
        agent, mcp_clients = await create_agent_executor(
            AgentRequest(
                disable_tools=True,
                enabled_skill_ids=[],
                model_name=model_name,
                model_provider_id=model_provider_id,
                chat_mode="fast",
                current_user_id=user_id,
                chat_id=chat_id,
                project_ctx=_project_ctx,
                ontology_runtime=ontology_runtime,
            )
        )
        history = await _prepare_history(session_messages or [], model_name)
        logger.warning(
            "[plan-generate] prepared %d history msgs from %d session msgs",
            len(history),
            len(session_messages or []),
        )
        history.extend(
            _build_plan_generation_messages(
                system_prompt, task_description, _build_file_context(uploaded_files or [])
            )
        )

        streaming_agent = StreamingAgent(agent, mcp_clients)
        full_text = ""
        try:
            async with aclosing(
                streaming_agent.stream(
                    history,
                    {
                        "user_id": user_id,
                        "model_name": model_name,
                        "model_provider_id": model_provider_id or "",
                        "enable_thinking": False,
                        "chat_mode": "fast",
                        "ontology_enabled": ontology_enabled,
                        "ontology_runtime": ontology_runtime,
                    },
                )
            ) as stream:
                async for event_type, payload in stream:
                    if event_type == "text_delta":
                        full_text += payload
                        yield {"type": "plan_generating", "delta": payload}
                    elif event_type == "error":
                        yield {"type": "plan_error", "error": str(payload)}
                        return
                    else:
                        logger.warning(
                            "[plan-generate] unexpected stream event '%s' (disable_tools=True)",
                            event_type,
                        )
        finally:
            await close_clients(mcp_clients)

        plan_data = _parse_plan_json(full_text)
        if not plan_data:
            yield {"type": "plan_error", "error": "AI 输出格式解析失败，请重试"}
            return

        valid_tools = _collect_valid_tool_names(enabled_mcp_ids)
        valid_skills = set(enabled_skill_ids) if enabled_skill_ids is not None else None
        valid_agents = {a.get("agent_id") for a in visible_agents}
        generated_at = utc_now().isoformat()
        steps = []
        for index, step_data in enumerate(plan_data.get("steps", [])):
            exp_tools = step_data.get("expected_tools") or []
            exp_skills = step_data.get("expected_skills") or []
            exp_agents = step_data.get("expected_agents") or []
            steps.append(
                {
                    "step_id": step_data.get("step_id") or f"step_{uuid.uuid4().hex[:16]}",
                    "step_order": index + 1,
                    "title": step_data.get("title", ""),
                    "description": step_data.get("description", ""),
                    "expected_tools": (
                        [t for t in exp_tools if t in valid_tools]
                        if valid_tools is not None
                        else exp_tools
                    ),
                    "expected_skills": (
                        [s for s in exp_skills if s in valid_skills]
                        if valid_skills is not None
                        else exp_skills
                    ),
                    "expected_agents": [a for a in exp_agents if a in valid_agents],
                    "status": "pending",
                    "result_summary": None,
                    "ai_output": None,
                    "error_message": None,
                    "started_at": None,
                    "completed_at": None,
                }
            )

        agent_name_map = (
            {a.get("agent_id"): a.get("name", a.get("agent_id", "")) for a in visible_agents}
            if visible_agents
            else {}
        )
        event: Dict[str, Any] = {
            "type": "plan_generated",
            "plan_id": f"plan_{uuid.uuid4().hex[:16]}",
            "title": plan_data.get("title", "未命名计划"),
            "description": plan_data.get("description", ""),
            "task_input": task_description,
            "status": "draft",
            "total_steps": len(steps),
            "completed_steps": 0,
            "result_summary": None,
            "steps": steps,
            "created_at": generated_at,
            "updated_at": generated_at,
        }
        if agent_name_map:
            event["agent_name_map"] = agent_name_map
        event["usage"] = await streaming_agent.aget_usage()
        yield event
    except Exception as exc:
        logger.exception("Plan generation failed")
        yield {"type": "plan_error", "error": f"计划生成失败: {exc}"}


def _parse_plan_json(text: str) -> Optional[Dict[str, Any]]:
    """Extract JSON plan from AI output, handling markdown fences."""
    text = text.strip()
    candidates = [text]
    if match := re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL):
        candidates.append(match.group(1).strip())
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for cand in candidates:
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            continue
    return None

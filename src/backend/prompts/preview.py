"""What the prompt console shows before anyone runs an agent: rendered system prompts.

``runtime_preview`` assembles a real agent and reads the prompt it would send, tool schemas
included. ``static_preview`` is the fallback from the stored parts alone.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.agent.prompt_pool import rendering as prompt_rendering_module
from core.agent.prompt_pool import versions as prompt_versions_module
from core.foundation.config.store.execution_options import code_capability_enabled
from core.foundation.db.threads import run_in_session
from prompts.prompt_config import load_prompt_config
from prompts.provider import FilesystemPromptProvider
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def _resolve_prompt_dir() -> Path:
    from prompts.prompt_runtime import _resolve_prompt_dir

    raw = (
        getattr(load_prompt_config().system_prompt, "prompt_dir", None)
        or "./prompts/prompt_text/default"
    )
    return _resolve_prompt_dir(raw)


def load_filesystem_parts() -> Dict[str, Dict[str, Any]]:
    config = load_prompt_config()
    provider = FilesystemPromptProvider(prompt_dir=_resolve_prompt_dir(), strict_vars=False)
    fs_parts: Dict[str, Dict[str, Any]] = {}
    for idx, raw_id in enumerate(config.system_prompt.parts or []):
        part_id = raw_id.strip()
        if not part_id:
            continue
        fs_parts[part_id] = {
            "part_id": part_id,
            "content": provider.get_prompt(part_id, "system", vars={}),
            "display_name": part_id.split("/")[-1] if "/" in part_id else part_id,
            "sort_order": idx * 10,
            "is_enabled": True,
            "source": "file",
        }
    return fs_parts


def _tool_name_from_schema(schema: Dict[str, Any]) -> str:
    func = schema.get("function") if isinstance(schema, dict) else None
    return str(func.get("name") or "") if isinstance(func, dict) else ""


def _render_tool_schema_appendix(tool_schemas: List[Dict[str, Any]]) -> str:
    if not tool_schemas:
        return ""
    lines = [
        "## 运行时工具描述（tool schemas）",
        "",
        "以下工具描述由模型的工具 schema 通道注入，不是 system prompt 文本；后台预览将其展开，便于审计完整运行时上下文。",
    ]
    for schema in tool_schemas:
        func = schema.get("function") if isinstance(schema, dict) else None
        name = str(func.get("name") or "").strip() if isinstance(func, dict) else ""
        if not name:
            continue
        desc = str(func.get("description") or "").strip()
        props = (
            (func.get("parameters") or {}).get("properties")
            if isinstance(func.get("parameters"), dict)
            else None
        )
        param_names = [str(k) for k in props.keys()] if isinstance(props, dict) else []
        lines.extend(["", f"### {name}"])
        if desc:
            lines.append(desc)
        if param_names:
            lines.append("参数：" + ", ".join(f"`{p}`" for p in param_names))
    return "\n".join(lines).strip()


def _active_prompt_versions(db: Session):
    active = prompt_versions_module.get_active_version("system", db=db)
    code_active = prompt_versions_module.get_active_version("code_exec", db=db)
    code_seg = (
        prompt_rendering_module.render_kind_segment("code_exec", db)
        if code_capability_enabled()
        else ""
    )
    return active, code_active, code_seg


async def runtime_preview(*, approval_mode: Optional[str] = None) -> Optional[Dict[str, Any]]:
    clients: List[Any] = []
    try:
        from core.agent.assembly import AgentRequest, create_agent_executor

        agent, clients = await create_agent_executor(
            AgentRequest(
                current_user_id="admin_preview",
                chat_id="admin_prompt_preview",
                approval_mode=approval_mode,
            )
        )
        toolkit = getattr(agent, "toolkit", None)
        tool_schemas = toolkit.get_json_schemas() if toolkit else []
        skill_prompt = (
            (toolkit.get_agent_skill_prompt() or "")
            if toolkit and hasattr(toolkit, "get_agent_skill_prompt")
            else ""
        )
        system_prompt = (
            getattr(agent, "_jx_compaction_system_prompt", None)
            or getattr(agent, "sys_prompt", None)
            or getattr(agent, "_sys_prompt", None)
            or ""
        )
        if not system_prompt:
            return None
        tool_appendix = _render_tool_schema_appendix(tool_schemas)
        audit_prompt = (
            system_prompt
            + "\n\n<!-- ↓↓↓ 工具描述由 tool schemas 注入；以下为后台审计展开 ↓↓↓ -->\n\n"
            + tool_appendix
            if tool_appendix
            else system_prompt
        )
        active, code_active, code_seg = await run_in_session(_active_prompt_versions)
        enabled_parts = sum(
            1
            for p in ((active.get("parts") if active else []) or [])
            if p.get("is_enabled", True) and (p.get("content") or "").strip()
        )
        return {
            "prompt": audit_prompt,
            "system_prompt": system_prompt,
            "part_count": enabled_parts + bool(code_seg) + bool(skill_prompt) + bool(tool_appendix),
            "char_count": len(audit_prompt),
            "system_prompt_char_count": len(system_prompt),
            "skill_prompt_char_count": len(skill_prompt),
            "tool_schema_char_count": len(tool_appendix),
            "active_version": f"{active['kind']}/{active['id']}" if active else None,
            "code_capability_active_version": (
                f"{code_active['kind']}/{code_active['id']}" if code_active else None
            ),
            "code_capability_appended": bool(code_seg),
            "skill_prompt_appended": bool(skill_prompt),
            "tool_schema_appended": bool(tool_appendix),
            "tool_schema_count": len(tool_schemas),
            "tool_names": [n for s in tool_schemas if (n := _tool_name_from_schema(s))],
            "tool_schemas": tool_schemas,
            "preview_mode": "runtime",
        }
    except Exception as exc:
        logger.warning("runtime prompt preview failed; using static fallback: %s", exc)
        return None
    finally:
        if clients:
            try:
                from core.agent.mcp.cleanup import close_clients

                await close_clients(clients)
            except Exception as exc:
                logger.warning("runtime prompt preview client cleanup failed: %s", exc)


def static_preview(db: Session) -> Dict[str, Any]:
    active = prompt_versions_module.get_active_version("system", db=db)
    if active and active.get("parts"):
        raw_parts = active["parts"]
        base: Dict[str, Any] = {"active_version": f"{active['kind']}/{active['id']}"}
    else:
        raw_parts = list(load_filesystem_parts().values())
        base = {}
    chunks = [
        (p.get("content") or "").strip()
        for p in raw_parts
        if p.get("is_enabled", True) and (p.get("content") or "").strip()
    ]
    prompt, part_count = "\n\n".join(chunks), len(chunks)
    seg = ""
    if code_capability_enabled():
        try:
            seg = prompt_rendering_module.render_kind_segment("code_exec", db) or ""
        except Exception:
            seg = ""
    if seg:
        prompt += (
            "\n\n<!-- ↓↓↓ 代码执行能力段（CODE_CAPABILITY_ENABLED 全模式"
            "注入，运行时由 agent_factory 追加；编辑请到「代码执行」提示词版本池）"
            " ↓↓↓ -->\n\n" + seg
        )
        part_count += 1
    base.update(
        {
            "prompt": prompt,
            "system_prompt": prompt,
            "part_count": part_count,
            "char_count": len(prompt),
            "code_capability_appended": bool(seg),
            "skill_prompt_appended": False,
            "tool_schema_appended": False,
            "tool_schema_count": 0,
            "tool_names": [],
            "tool_schemas": [],
            "preview_mode": "static_fallback",
        }
    )
    return base


async def preview_desktop_version(version: Dict[str, Any]) -> Dict[str, Any]:
    """Render a desktop prompt version without activating it or launching an agent."""
    from core.foundation.config.local_mode import local_mode_enabled
    from core.workspace.sandbox.path_rules.desktop import workspace_directory
    from core.workspace.sandbox.path_rules.paths import WORKSPACE
    from prompts.constants import SKIP_PARTS
    from prompts.desktop_templates import desktop_version, render_desktop_part
    from prompts.prompt_runtime import build_system_prompt

    local = local_mode_enabled()
    ctx = {"chat_id": "admin_prompt_preview", "approval_mode": "ask"}
    with desktop_version(version):
        if not local:
            ctx["preview_environment"] = (
                render_desktop_part(
                    "environment",
                    environment_xml=(
                        "<environment_context>\n  <cwd>{runtime.cwd}</cwd>\n"
                        "  <os>{runtime.os}</os>\n  <os_release>{runtime.os_release}</os_release>\n"
                        "  <architecture>{runtime.architecture}</architecture>\n"
                        "  <shell>{runtime.shell}</shell>\n  <shell_executable>{runtime.shell_executable}</shell_executable>\n"
                        "  <current_date>{runtime.current_date}</current_date>\n  <timezone>{runtime.timezone}</timezone>\n"
                        "  <filesystem>{runtime.filesystem}</filesystem>\n</environment_context>"
                    ),
                )
                or " "
            )
        prompt = build_system_prompt(load_prompt_config(), ctx, desktop_preview=True)
        if code_capability_enabled():
            parts = await run_in_session(
                lambda db: prompt_rendering_module.effective_parts("code_exec", db=db)
            )
            prompt += "\n\n" + "\n\n".join(
                p["content"]
                for p in sorted(parts, key=lambda p: p.get("sort_order", 0))
                if p.get("is_enabled", True) and p.get("part_id") not in SKIP_PARTS["code_exec"]
            )
        tool = render_desktop_part(
            "bash_tool",
            cwd=workspace_directory(WORKSPACE, ctx["chat_id"]) if local else "{runtime.cwd}",
        )
        runtime = await runtime_preview(approval_mode="ask") if local else None
        if runtime:
            prompt = runtime["prompt"]
        conditional = {
            p["part_id"]: p.get("content", "")
            for p in version.get("parts", [])
            if p.get("is_enabled", True)
            and p["part_id"] not in {"environment", "guidance", "bash_tool"}
        }
    return {
        "prompt": prompt,
        "bash_tool": tool,
        "conditional_parts": conditional,
        "environment_source": "local_host" if local else "runtime_placeholders",
        "version_id": version["id"],
        "preview_mode": "runtime" if runtime else "template",
    }

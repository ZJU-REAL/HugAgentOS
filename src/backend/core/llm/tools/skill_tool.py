"""Path-guarded ``view_text_file`` tool for reading Agent Skills and injecting SKILL.md runtime hints."""

from __future__ import annotations

import asyncio
import json
import logging
import os as _os
from pathlib import Path
from typing import Any

from agentscope.message import TextBlock
from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk

from core.capabilities.constants import SKILL_MD_NAME, SKILL_VIEW_ROOT
from core.capabilities.skills.loader_factory import get_skill_loader
from core.capabilities.skills.store.index import lists_from_metadata
from core.harness import log_writer, run_overrides
from core.llm.factory.tools.definitions import function_tool

logger = logging.getLogger(__name__)


def _resolve_skill_path(file_path: str, loader: Any = None) -> str | None:
    from core.sandbox.workspace.resolution import path_rules

    return path_rules().resolve_skill_file(file_path, loader)


def _extract_skill_id_from_skill_file(file_path: str) -> str | None:
    path = Path(file_path)
    return (path.parent.name.strip() or None) if path.name == SKILL_MD_NAME else None


def _build_skill_bash_hint(loader: Any, skill_id: str, skill_dir: str, spec: Any = None) -> str | None:
    if spec is None:
        spec = loader.load_skill_full(skill_id)
    if not spec:
        return None
    from core.capabilities.skills.config import model_facing_skill_dir
    from core.config.local_mode import local_mode_enabled
    from core.sandbox.workspace.resolution import path_rules

    name = getattr(spec, "name", skill_id) or skill_id
    sandbox_dir = model_facing_skill_dir(skill_id, skill_dir)
    quote = path_rules().quote_shell_path
    scripts = list(getattr(spec, "executable_scripts", None) or [])
    first = (scripts[0].get("name") or "").strip() if scripts else ""
    example_cmd = (
        f"{'bash' if first.endswith('.sh') else 'python'} {quote(sandbox_dir + '/' + first)}"
        if first else f"ls -- {quote(sandbox_dir)}"
    )
    delivery = (
        ["脚本产出文件后，直接交付真实绝对路径：", '  pin_to_workspace(file_paths=["<cwd>/output.docx"])']
        if local_mode_enabled()
        else ["脚本产出文件后，登记成可下载的 artifact：", '  sandbox_get_artifact(src_path="output.docx")']
    )
    return "\n".join([
        "", "----- Runtime Hint -----",
        f"当前已加载技能：{name}",
        f"技能目录：{sandbox_dir}/。脚本使用绝对路径启动，输入输出相对当前工作目录。",
        "调用方式：使用 `Bash` 工具，按 SKILL.md 给出的命令拼接，例如：",
        f"  Bash(command={json.dumps(example_cmd, ensure_ascii=False)})",
        "若用户上传的文件需要传给脚本：",
        '  sandbox_put_artifact(artifact_id="ua_xxx", dest_path="input.docx")',
        *delivery,
    ])


def _published_skill_file(file_path: str) -> tuple[str, str] | None:
    from core.capabilities.skills.store.files import safe_relative, safe_skill_id

    norm = file_path.replace("\\", "/")
    if not norm.startswith(SKILL_VIEW_ROOT + "/"):
        return None
    skill_id, _, rel = norm[len(SKILL_VIEW_ROOT) + 1 :].partition("/")
    try:
        return safe_skill_id(skill_id), safe_relative(rel)
    except ValueError:
        return None


def _resolve_registered(file_path: str, allowed_dirs: list[str]) -> str | None:
    if (published := _published_skill_file(file_path)) is None:
        return None
    skill_id, rel = published
    for folder in allowed_dirs:
        if _os.path.basename(folder.rstrip("/\\")) == skill_id and _os.path.isdir(folder):
            if _os.path.exists(candidate := _os.path.join(folder, rel)):
                return candidate
    return None


def _published_allowed(skill_id: str, allowed_dirs: list[str]) -> bool:
    allowed = set(allowed_dirs)
    return SKILL_VIEW_ROOT in allowed or f"{SKILL_VIEW_ROOT}/{skill_id}" in allowed


def _read_published(skill_id: str, rel: str, user_id: str | None) -> bytes | None:
    from core.capabilities.skills.store import read as store_read

    try:
        return store_read.read_file(skill_id, rel, user_id)
    except FileNotFoundError:
        if store_read.manifest(skill_id, user_id) is None:
            return None
        raise


def _read_lines(path: str) -> list[str]:
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.readlines()


def _draft_skill_file(file_path: str, loader: Any) -> tuple[str, str, str] | None:
    from core.harness.run_overrides import current

    overrides = current()
    if overrides is None or not overrides.skills or not hasattr(loader, "draft_dir"):
        return None
    norm = file_path.replace("\\", "/")
    for skill_id in overrides.skills:
        draft_dir = loader.draft_dir(skill_id).replace("\\", "/").rstrip("/")
        if norm.startswith(draft_dir + "/"):
            return skill_id, norm[len(draft_dir) + 1 :], draft_dir
    parts = norm.split("/")
    for i in range(len(parts) - 2, -1, -1):
        if parts[i] == "skills" and i + 2 <= len(parts) - 1 and parts[i + 1] in overrides.skills:
            return parts[i + 1], "/".join(parts[i + 2 :]), loader.draft_dir(parts[i + 1])
    return None


def _denied(requested_path: str) -> str:
    return (
        "Error: Access denied. This file is not in a skill enabled for this turn.\n"
        f"Requested: {requested_path}\n"
        "Do not read it another way (for example with Bash); tell the user "
        "the skill is unavailable, or load its plugin first if one is listed."
    )


def _select_lines(lines: list[str], ranges: list[int] | None) -> str:
    if ranges and isinstance(ranges, list) and len(ranges) >= 2:
        return "".join(lines[max(1, int(ranges[0])) - 1 : min(len(lines), int(ranges[1]))])
    return "".join(lines)


def _logged_skill_version(loader: Any, skill_id: str, spec: Any) -> str | None:
    try:
        meta = (loader.load_all_metadata() or {}).get(skill_id)
    except Exception:  # noqa: BLE001
        meta = None
    if meta is not None and getattr(meta, "version", None):
        return str(meta.version)
    return getattr(spec, "version", None) if spec else None


def _skill_call_record(loader: Any, skill_id: str, spec: Any, prepared: Any) -> dict:
    source = loader.get_skill_source(skill_id)
    if prepared is not None and skill_id in prepared.bindings:
        from core.capabilities.constants import BUILTIN_PROFILE, LOCAL_PROFILE

        source = "local" if prepared.bindings[skill_id]["profile"] in (LOCAL_PROFILE, BUILTIN_PROFILE) else "cloud"
    return {
        "skill_id": skill_id,
        "skill_name": getattr(spec, "name", skill_id) if spec else skill_id,
        "skill_version": _logged_skill_version(loader, skill_id, spec),
        "skill_source": source,
        "invocation_type": "view",
        "script_name": None,
        "status": "success",
    }


def _chunk(text: str) -> ToolChunk:
    return ToolChunk(content=[TextBlock(type="text", text=text)])


def register_sandboxed_view_text_file(
    toolkit: Toolkit,
    allowed_dirs: list[str],
    loader: Any,
    loaded_skill_ids: set[str] | None = None,
    user_id: str | None = None,
    user_question: str = "",
) -> None:
    """Register a sandboxed view_text_file tool.

    ``allowed_dirs`` is read on every call, not copied: skills a plugin
    activates mid-run append their directories to the same list.
    """

    # The allow-list resolved through symlinks, re-resolved only when the list
    # itself changed (plugin activation appends to it). Each read still
    # resolves the path it asks for.
    resolved_allowed: list[tuple[tuple[str, ...], tuple[str, ...]]] = []

    def _resolved_allowed_dirs() -> tuple[str, ...]:
        current = tuple(allowed_dirs)
        if not resolved_allowed or resolved_allowed[0][0] != current:
            resolved_allowed[:] = [(current, tuple(_os.path.realpath(d) for d in current))]
        return resolved_allowed[0][1]

    async def view_text_file(
        file_path: str,
        ranges: list[int] | None = None,
    ) -> ToolChunk:
        """View file content within allowed skill directories."""
        from core.harness.registry.skill_content import adapt_skill_content

        requested_path = file_path
        prepared = getattr(loader, "capability_run", None)

        if (draft := _draft_skill_file(file_path, loader)) is not None:
            from core.capabilities.skills.override_loader import draft_file_text

            draft_id, draft_rel, draft_root = draft
            if (draft_text := draft_file_text(draft_id, draft_rel)) is None:
                return _chunk(f"Error: File not found in skill {draft_id}: {draft_rel}")
            _text = adapt_skill_content(_select_lines(draft_text.splitlines(keepends=True), ranges), user_id)
            return await _finish(_os.path.join(draft_root, draft_rel), _text, file_path, draft_skill_id=draft_id)

        published = _published_skill_file(file_path) if prepared is None and lists_from_metadata(loader) else None
        if published is not None:
            skill_id, rel = published
            if not _published_allowed(skill_id, allowed_dirs):
                return _chunk(_denied(requested_path))
            try:
                data = await asyncio.to_thread(_read_published, skill_id, rel, user_id)
            except FileNotFoundError:
                return _chunk(f"Error: File not found in skill {skill_id}: {rel}")
            except Exception as _e:  # noqa: BLE001
                return _chunk(f"Error reading file: {_e}")
            if data is None:
                return _chunk(_denied(requested_path))
            _text = adapt_skill_content(_select_lines(data.decode("utf-8", errors="replace").splitlines(keepends=True), ranges), user_id)
            return await _finish(file_path, _text, file_path)

        if prepared is not None:
            from core.harness.capability_errors import CapabilityError
            from core.harness.registry.capability_runtime import validate

            try:
                req_name = _extract_skill_id_from_skill_file(file_path)
                if req_name not in prepared.bindings:
                    rp = _os.path.realpath(file_path)
                    req_name = next(
                        (n for n in prepared.bindings if rp.startswith(_os.path.realpath(loader.get_skill_dir(n) or "") + _os.sep)),
                        None,
                    )
                if req_name is not None:
                    await asyncio.to_thread(validate, prepared, only_skill=req_name)
            except (CapabilityError, OSError):
                return _chunk("该技能当前不可读取或已停用；未执行该能力。请向用户说明并继续处理可完成的部分。")

        real = _os.path.realpath(_os.path.expanduser(file_path))
        if not _os.path.exists(real):
            if resolved := (_resolve_registered(file_path, allowed_dirs) or _resolve_skill_path(file_path, loader)):
                file_path, real = resolved, _os.path.realpath(resolved)

        if not any(real.startswith(d + _os.sep) or real == d for d in _resolved_allowed_dirs()):
            return _chunk(_denied(requested_path))
        try:
            _text = adapt_skill_content(_select_lines(await asyncio.to_thread(_read_lines, real), ranges), user_id)
        except Exception as _e:  # noqa: BLE001
            return _chunk(f"Error reading file: {_e}")
        return await _finish(real, _text, file_path)

    async def _finish(real: str, _text: str, file_path: str, *, draft_skill_id: str | None = None) -> ToolChunk:
        prepared = getattr(loader, "capability_run", None)
        resp = _chunk(_text)
        if _os.path.basename(real) == SKILL_MD_NAME:
            from core.config.local_mode import local_mode_enabled

            if local_mode_enabled() and "sandbox_get_artifact" in _text:
                resp.content.append(TextBlock(
                    type="text",
                    text=(
                        "本机交付适配：本环境不提供 sandbox_get_artifact。"
                        "本技能中的导出后交付步骤改为直接调用 "
                        "pin_to_workspace(file_paths=[文件真实绝对路径])；无需先获取 file_id。"
                        "设计选择器的候选截图不要交付，使用 choose_design 的 image_path 参数。"
                    ),
                ))
            skill_dir = _os.path.dirname(real)
            skill_id = _extract_skill_id_from_skill_file(file_path)
            if draft_skill_id is not None:
                skill_id = draft_skill_id
            elif prepared is not None:
                skill_id = next((n for n in prepared.bindings if _os.path.realpath(loader.get_skill_dir(n)) == skill_dir), None)
            if loaded_skill_ids is not None and skill_id:
                loaded_skill_ids.add(skill_id)
            for i, block in enumerate(resp.content):
                text = block.get("text", "") if isinstance(block, dict) else getattr(block, "text", "")
                if "{baseDir}" in text:
                    from core.capabilities.skills.config import model_facing_skill_dir

                    directory = model_facing_skill_dir(skill_id or "", skill_dir).replace(chr(92), "/")
                    resp.content[i] = TextBlock(type="text", text=text.replace("{baseDir}", directory))
            if skill_id:
                spec = await asyncio.to_thread(loader.load_skill_full, skill_id)
                if runtime_hint := _build_skill_bash_hint(loader, skill_id, skill_dir, spec=spec):
                    resp.content.append(TextBlock(type="text", text=runtime_hint))
                from core.harness.registry.skill_appendix import has_skill_appendix_providers, skill_appendix

                if has_skill_appendix_providers():
                    for extra in await asyncio.to_thread(skill_appendix, skill_id, user_question or "", str(user_id or "")):
                        resp.content.append(TextBlock(type="text", text=extra))
                if run_overrides.records_logs():
                    try:
                        log_writer.schedule_skill_call_write(await asyncio.to_thread(_skill_call_record, loader, skill_id, spec, prepared))
                    except Exception:
                        logger.debug("skill view log failed", exc_info=True)
        return resp

    toolkit.append(function_tool(view_text_file))

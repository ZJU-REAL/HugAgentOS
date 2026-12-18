"""Skill-loading agent tool.

A path-guarded ``view_text_file`` that lets the model read Agent Skills from
the sandboxed skill directories, and injects the runtime hint when a
``SKILL.md`` is read.
"""

from __future__ import annotations
from core.llm.factory.tools.definitions import function_tool
from core.harness import log_writer, run_overrides

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from agentscope.message import TextBlock
from agentscope.tool import Toolkit

# AgentScope 2.0: tool functions must return ToolChunk.
from agentscope.tool._response import ToolChunk

from core.capabilities.skills.loader_factory import get_skill_loader
from core.capabilities.skills.store.index import lists_from_metadata
from core.capabilities.constants import SKILL_MD_NAME, SKILL_VIEW_ROOT

logger = logging.getLogger(__name__)


def _resolve_skill_path(file_path: str, loader: Any = None) -> str | None:
    from core.sandbox.workspace.resolution import path_rules
    return path_rules().resolve_skill_file(file_path, loader)


def _extract_skill_id_from_skill_file(file_path: str) -> str | None:
    """Best-effort skill id extraction from a resolved SKILL.md path."""
    path = Path(file_path)
    if path.name != SKILL_MD_NAME:
        return None
    skill_id = path.parent.name.strip()
    return skill_id or None


def _build_skill_bash_hint(
    loader: Any,
    skill_id: str,
    skill_dir: str,
    spec: Any = None,
) -> str | None:
    """Tell the model the skill is ready and can be invoked via the Bash tool.

    Difference from the old ``_build_skill_script_runtime_hint``:
    - No longer enumerates ``executable_scripts`` —— script invocation all goes through Bash + relative paths
    - No longer requires the two parameters ``skill_id``/``script_name`` —— Bash assembles the command directly
    - Adds a getting-started hint for ``sandbox_put_artifact`` / ``sandbox_get_artifact``
    """
    if spec is None:
        spec = loader.load_skill_full(skill_id)
    if not spec:
        return None

    name = getattr(spec, "name", skill_id) or skill_id
    from core.capabilities.skills.config import model_facing_skill_dir

    sandbox_dir = model_facing_skill_dir(skill_id, skill_dir)

    from core.sandbox.workspace.resolution import path_rules

    quote = path_rules().quote_shell_path
    scripts = list(getattr(spec, "executable_scripts", None) or [])
    first = (scripts[0].get("name") or "").strip() if scripts else ""
    if first:
        interpreter = "bash" if first.endswith(".sh") else "python"
        example_cmd = f"{interpreter} {quote(sandbox_dir + '/' + first)}"
    else:
        example_cmd = f"ls -- {quote(sandbox_dir)}"

    lines = [
        "",
        "----- Runtime Hint -----",
        f"当前已加载技能：{name}",
        f"技能目录：{sandbox_dir}/。脚本使用绝对路径启动，输入输出相对当前工作目录。",
        "调用方式：使用 `Bash` 工具，按 SKILL.md 给出的命令拼接，例如：",
        f"  Bash(command={json.dumps(example_cmd, ensure_ascii=False)})",
        "若用户上传的文件需要传给脚本：",
        '  sandbox_put_artifact(artifact_id="ua_xxx", dest_path="input.docx")',
    ]
    from core.config.local_mode import local_mode_enabled
    if local_mode_enabled():
        lines.extend([
            "脚本产出文件后，直接交付真实绝对路径：",
            '  pin_to_workspace(file_paths=["<cwd>/output.docx"])',
        ])
    else:
        lines.extend([
            "脚本产出文件后，登记成可下载的 artifact：",
            '  sandbox_get_artifact(src_path="output.docx")',
        ])
    return "\n".join(lines)


def _published_skill_file(file_path: str) -> tuple[str, str] | None:
    """``(skill_id, relative path)`` for a path under the sandbox skill view."""
    from core.capabilities.skills.store.files import safe_relative, safe_skill_id

    norm = file_path.replace("\\", "/")
    if not norm.startswith(SKILL_VIEW_ROOT + "/"):
        return None
    skill_id, _, rel = norm[len(SKILL_VIEW_ROOT) + 1:].partition("/")
    try:
        return safe_skill_id(skill_id), safe_relative(rel)
    except ValueError:
        return None


def _resolve_registered(file_path: str, allowed_dirs: list[str]) -> str | None:
    """Map ``/workspace/skills/<id>/<path>`` onto the folder this turn registered for ``<id>``.

    Draft and local runs register local folders named after the skill; reading
    through them needs no new copy and stays inside this turn's allow-list.
    """
    import os as _os

    published = _published_skill_file(file_path)
    if published is None:
        return None
    skill_id, rel = published
    for folder in allowed_dirs:
        if _os.path.basename(folder.rstrip("/\\")) == skill_id and _os.path.isdir(folder):
            candidate = _os.path.join(folder, rel)
            if _os.path.exists(candidate):
                return candidate
    return None


def _published_allowed(skill_id: str, allowed_dirs: list[str]) -> bool:
    """Whether this turn may read the skill: registered or activated for it, or any
    skill of its user when the turn is unscoped (``VIEW_ROOT`` on the list)."""
    from core.capabilities.constants import SKILL_VIEW_ROOT

    allowed = set(allowed_dirs)
    return SKILL_VIEW_ROOT in allowed or f"{SKILL_VIEW_ROOT}/{skill_id}" in allowed


def _read_published(skill_id: str, rel: str, user_id: str | None) -> bytes | None:
    """The file, or None when the skill is not one this user may read."""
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
    """``(skill_id, relative path, draft dir)`` when this run reads a draft skill's file.

    Only a run with skill overrides (``core.harness.run_overrides``) has drafts. The model
    addresses a skill as ``.../skills/<id>/<path>`` or by the draft directory itself.
    """
    from core.harness.run_overrides import current

    overrides = current()
    if overrides is None or not overrides.skills or not hasattr(loader, "draft_dir"):
        return None
    norm = file_path.replace("\\", "/")
    for skill_id in overrides.skills:
        draft_dir = loader.draft_dir(skill_id).replace("\\", "/").rstrip("/")
        if norm.startswith(draft_dir + "/"):
            return skill_id, norm[len(draft_dir) + 1:], draft_dir
    parts = norm.split("/")
    for i in range(len(parts) - 2, -1, -1):
        if parts[i] == "skills" and i + 2 <= len(parts) - 1 and parts[i + 1] in overrides.skills:
            skill_id = parts[i + 1]
            return skill_id, "/".join(parts[i + 2:]), loader.draft_dir(skill_id)
    return None


def _denied(requested_path: str) -> str:
    # Echo the model's own path: a mapped host path means nothing inside the
    # sandbox and sends the model looking for other tools.
    return (
        "Error: Access denied. This file is not in a skill enabled for this turn.\n"
        f"Requested: {requested_path}\n"
        "Do not read it another way (for example with Bash); tell the user "
        "the skill is unavailable, or load its plugin first if one is listed."
    )


def _select_lines(lines: list[str], ranges: list[int] | None) -> str:
    if ranges and isinstance(ranges, list) and len(ranges) >= 2:
        start = max(1, int(ranges[0]))
        end = min(len(lines), int(ranges[1]))
        return "".join(lines[start - 1:end])
    return "".join(lines)


def _logged_skill_version(loader: Any, skill_id: str, spec: Any) -> str | None:
    """The version that ran: the catalog's (admin row label, or ``draft``), else frontmatter."""
    try:
        meta = (loader.load_all_metadata() or {}).get(skill_id)
    except Exception:  # noqa: BLE001
        meta = None
    if meta is not None and getattr(meta, "version", None):
        return str(meta.version)
    return getattr(spec, "version", None) if spec else None


def _skill_call_record(loader: Any, skill_id: str, spec: Any, prepared: Any) -> dict:
    """The skill_call log row for a SKILL.md read, from the spec the read already loaded."""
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
    import os as _os

    async def view_text_file(
        file_path: str,
        ranges: list[int] | None = None,
    ) -> ToolChunk:
        """View file content within allowed skill directories."""
        requested_path = file_path
        prepared = getattr(loader, "capability_run", None)
        draft = _draft_skill_file(file_path, loader)
        if draft is not None:
            # This run tries a draft of the skill: serve the draft, never the live files.
            from core.capabilities.skills.override_loader import draft_file_text
            from core.harness.registry.skill_content import adapt_skill_content

            draft_id, draft_rel, draft_root = draft
            draft_text = draft_file_text(draft_id, draft_rel)
            if draft_text is None:
                return ToolChunk(content=[TextBlock(
                    type="text", text=f"Error: File not found in skill {draft_id}: {draft_rel}",
                )])
            real = _os.path.join(draft_root, draft_rel)
            _text = adapt_skill_content(
                _select_lines(draft_text.splitlines(keepends=True), ranges), user_id
            )
            return await _finish(real, _text, file_path, draft_skill_id=draft_id)
        published = _published_skill_file(file_path) if prepared is None and lists_from_metadata(loader) else None
        if published is not None:
            # Server: the file comes from the skill's published copy, which holds
            # only skills this user may read (shared ones and their own).
            skill_id, rel = published
            if not _published_allowed(skill_id, allowed_dirs):
                return ToolChunk(content=[TextBlock(type="text", text=_denied(requested_path))])
            try:
                data = await asyncio.to_thread(_read_published, skill_id, rel, user_id)
            except FileNotFoundError:
                return ToolChunk(content=[TextBlock(
                    type="text", text=f"Error: File not found in skill {skill_id}: {rel}",
                )])
            except Exception as _e:  # noqa: BLE001
                return ToolChunk(content=[TextBlock(type="text", text=f"Error reading file: {_e}")])
            if data is None:
                return ToolChunk(content=[TextBlock(type="text", text=_denied(requested_path))])
            from core.harness.registry.skill_content import adapt_skill_content

            _text = adapt_skill_content(_select_lines(
                data.decode("utf-8", errors="replace").splitlines(keepends=True), ranges), user_id)
            return await _finish(file_path, _text, file_path)
        if prepared is not None:
            from core.harness.registry.capability_runtime import validate
            from core.harness.capability_errors import CapabilityError

            try:
                # Check only the file's skill. An unrelated skill cannot block this read.
                requested_name = _extract_skill_id_from_skill_file(file_path)
                if requested_name not in prepared.bindings:
                    requested_name = next(
                        (
                            name
                            for name in prepared.bindings
                            if _os.path.realpath(file_path).startswith(
                                _os.path.realpath(loader.get_skill_dir(name) or "") + _os.sep
                            )
                        ),
                        None,
                    )
                # 路径落不到任何一个已授权技能上：交给下面的目录白名单判定，
                # 由它给出明确的拒绝，而不是含糊地说「技能暂不可用」。
                if requested_name is not None:
                    await asyncio.to_thread(validate, prepared, only_skill=requested_name)
            except (CapabilityError, OSError):
                return ToolChunk(
                    content=[
                        TextBlock(
                            type="text",
                            text="该技能当前不可读取或已停用；未执行该能力。请向用户说明并继续处理可完成的部分。",
                        )
                    ]
                )
            mapped = _resolve_skill_path(file_path, loader)
            if mapped:
                file_path = mapped
        real = _os.path.realpath(_os.path.expanduser(file_path))

        if not _os.path.exists(real):
            resolved = _resolve_registered(file_path, allowed_dirs) or _resolve_skill_path(file_path, loader)
            if resolved:
                file_path = resolved
                real = _os.path.realpath(resolved)

        resolved_dirs = [_os.path.realpath(d) for d in list(allowed_dirs)]
        if not any(real.startswith(d + _os.sep) or real == d for d in resolved_dirs):
            return ToolChunk(content=[TextBlock(type="text", text=_denied(requested_path))])

        # AgentScope 2.0: the private agentscope.tool._text_file subpackage has been removed. Inline an
        # equivalent text-file read (optional [start, end] 1-indexed line range).
        try:
            _lines = await asyncio.to_thread(_read_lines, real)
            _text = _select_lines(_lines, ranges)
            from core.harness.registry.skill_content import adapt_skill_content
            _text = adapt_skill_content(_text, user_id)
        except Exception as _e:  # noqa: BLE001
            return ToolChunk(content=[TextBlock(
                type="text", text=f"Error reading file: {_e}",
            )])
        return await _finish(real, _text, file_path)

    async def _finish(real: str, _text: str, file_path: str, *, draft_skill_id: str | None = None) -> ToolChunk:
        """Add the SKILL.md extras (delivery note, {baseDir}, runtime hint, appendix, log)."""
        prepared = getattr(loader, "capability_run", None)
        resp = ToolChunk(content=[TextBlock(type="text", text=_text)])

        if _os.path.basename(real) == SKILL_MD_NAME:
            from core.config.local_mode import local_mode_enabled
            if local_mode_enabled() and "sandbox_get_artifact" in _text:
                resp.content.append(TextBlock(
                    type="text",
                    text="本机交付适配：本环境不提供 sandbox_get_artifact。"
                    "本技能中的导出后交付步骤改为直接调用 "
                    "pin_to_workspace(file_paths=[文件真实绝对路径])；无需先获取 file_id。"
                    "设计选择器的候选截图不要交付，使用 choose_design 的 image_path 参数。",
                ))
            skill_dir = _os.path.dirname(real)
            skill_id = _extract_skill_id_from_skill_file(file_path)
            if draft_skill_id is not None:
                skill_id = draft_skill_id
            elif prepared is not None:
                skill_id = next((name for name in prepared.bindings
                                 if _os.path.realpath(loader.get_skill_dir(name)) == skill_dir), None)
            if loaded_skill_ids is not None and skill_id:
                loaded_skill_ids.add(skill_id)
            for i, block in enumerate(resp.content):
                text = block.get("text", "") if isinstance(block, dict) else getattr(block, "text", "")
                if "{baseDir}" in text:
                    from core.capabilities.skills.config import model_facing_skill_dir
                    directory = model_facing_skill_dir(skill_id or "", skill_dir).replace(chr(92), "/")
                    resp.content[i] = TextBlock(type="text", text=text.replace("{baseDir}", directory))
            if skill_id:
                # One spec per read, loaded off the event loop: the runtime hint and
                # the call log below both use it (a DB skill reads its row once).
                spec = await asyncio.to_thread(loader.load_skill_full, skill_id)
                runtime_hint = _build_skill_bash_hint(loader, skill_id, skill_dir, spec=spec)
                if runtime_hint:
                    resp.content.append(TextBlock(type="text", text=runtime_hint))

                # Installed modules (the case library) may append related material.
                from core.harness.registry.skill_appendix import (
                    has_skill_appendix_providers,
                    skill_appendix,
                )

                if has_skill_appendix_providers():
                    for extra in await asyncio.to_thread(
                        skill_appendix, skill_id, user_question or "", str(user_id or "")
                    ):
                        resp.content.append(TextBlock(type="text", text=extra))

                # ── Observability: record skill auto-load via view_text_file ──
                # A shadow rerun writes no call logs, so it skips these lookups too.
                if run_overrides.records_logs():
                    try:
                        log_writer.schedule_skill_call_write(await asyncio.to_thread(
                            _skill_call_record, loader, skill_id, spec, prepared
                        ))
                    except Exception:
                        logger.debug("skill view log failed", exc_info=True)

        return resp

    toolkit.append(function_tool(view_text_file))

"""Path-guarded ``view_text_file`` tool for reading Agent Skills and injecting SKILL.md runtime hints."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

from agentscope.message import TextBlock
from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.tools.results import text_result
from core.capabilities.constants import (
    BUILTIN_PROFILE,
    LOCAL_PROFILE,
    SKILL_MD_NAME,
    SKILL_VIEW_ROOT,
)
from core.capabilities.skills.loading.draft_loader import draft_file_text
from core.capabilities.skills.local_folders import model_facing_skill_dir
from core.capabilities.skills.store import read as store_read
from core.capabilities.skills.store.files import safe_relative, safe_skill_id
from core.capabilities.skills.store.index import lists_from_metadata
from core.foundation.config import local_mode
from core.foundation.harness import run_overrides
from core.foundation.harness.capability_errors import CapabilityError
from core.foundation.harness.registry import capability_runtime
from core.foundation.harness.registry.reading import (
    adapt_skill_content,
    has_skill_appendix_providers,
    skill_appendix,
)
from core.foundation.observability import log_writer
from core.workspace.sandbox.path_rules.resolution import current_rules

logger = logging.getLogger(__name__)


def _resolve_skill_path(file_path: str, loader: Any = None) -> str | None:
    return current_rules().resolve_skill_file(file_path, loader)


def _extract_skill_id_from_skill_file(file_path: str) -> str | None:
    path = Path(file_path)
    return (path.parent.name.strip() or None) if path.name == SKILL_MD_NAME else None


def _build_skill_bash_hint(skill_id: str, skill_dir: str, spec: Any) -> str | None:
    if not spec:
        return None
    name = getattr(spec, "name", skill_id) or skill_id
    sandbox_dir = model_facing_skill_dir(skill_id, skill_dir)
    quote = current_rules().quote_shell_path
    scripts = list(getattr(spec, "executable_scripts", None) or [])
    first = (scripts[0].get("name") or "").strip() if scripts else ""
    example_cmd = (
        f"{'bash' if first.endswith('.sh') else 'python'} {quote(sandbox_dir + '/' + first)}"
        if first
        else f"ls -- {quote(sandbox_dir)}"
    )
    delivery = (
        [
            "脚本产出文件后，直接交付真实绝对路径：",
            '  pin_to_workspace(file_paths=["<cwd>/output.docx"])',
        ]
        if local_mode.local_mode_enabled()
        else [
            "脚本产出文件后，登记成可下载的 artifact：",
            '  sandbox_get_artifact(src_path="output.docx")',
        ]
    )
    return "\n".join(
        [
            "",
            "----- Runtime Hint -----",
            f"当前已加载技能：{name}",
            f"技能目录：{sandbox_dir}/。脚本使用绝对路径启动，输入输出相对当前工作目录。",
            "调用方式：使用 `Bash` 工具，按 SKILL.md 给出的命令拼接，例如：",
            f"  Bash(command={json.dumps(example_cmd, ensure_ascii=False)})",
            "若用户上传的文件需要传给脚本：",
            '  sandbox_put_artifact(artifact_id="ua_xxx", dest_path="input.docx")',
            *delivery,
        ]
    )


def _published_skill_file(file_path: str) -> tuple[str, str] | None:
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
        if os.path.basename(folder.rstrip("/\\")) == skill_id and os.path.isdir(folder):
            if os.path.exists(candidate := os.path.join(folder, rel)):
                return candidate
    return None


def _published_allowed(skill_id: str, allowed_dirs: list[str]) -> bool:
    allowed = set(allowed_dirs)
    return SKILL_VIEW_ROOT in allowed or f"{SKILL_VIEW_ROOT}/{skill_id}" in allowed


def _read_published(skill_id: str, rel: str, user_id: str | None) -> bytes | None:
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
    overrides = run_overrides.current()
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
        source = (
            "local"
            if prepared.bindings[skill_id]["profile"] in (LOCAL_PROFILE, BUILTIN_PROFILE)
            else "cloud"
        )
    return {
        "skill_id": skill_id,
        "skill_name": getattr(spec, "name", skill_id) if spec else skill_id,
        "skill_version": _logged_skill_version(loader, skill_id, spec),
        "skill_source": source,
        "invocation_type": "view",
        "script_name": None,
        "status": "success",
    }


_LOCAL_DELIVERY_NOTE = (
    "本机交付适配：本环境不提供 sandbox_get_artifact。"
    "本技能中的导出后交付步骤改为直接调用 "
    "pin_to_workspace(file_paths=[文件真实绝对路径])；无需先获取 file_id。"
    "设计选择器的候选截图不要交付，使用 choose_design 的 image_path 参数。"
)
_REVOKED = "该技能当前不可读取或已停用；未执行该能力。请向用户说明并继续处理可完成的部分。"


class SkillFileReader:
    """Reads files of the skills a run may use, wherever a skill's files live.

    ``allowed_dirs`` is read on every call, not copied: skills a plugin
    activates mid-run append their directories to the same list.
    """

    def __init__(
        self,
        loader: Any,
        allowed_dirs: list[str],
        *,
        loaded_skill_ids: set[str] | None = None,
        user_id: str | None = None,
        user_question: str = "",
    ) -> None:
        self._loader, self._allowed_dirs = loader, allowed_dirs
        self._loaded_skill_ids = loaded_skill_ids
        self._user_id, self._user_question = user_id, user_question
        # The allow-list resolved through symlinks, re-resolved only when the list
        # itself changed (plugin activation appends to it). Each read still
        # resolves the path it asks for.
        self._resolved_allowed: tuple[tuple[str, ...], tuple[str, ...]] | None = None

    async def view(self, file_path: str, ranges: list[int] | None = None) -> ToolChunk:
        prepared = getattr(self._loader, "capability_run", None)
        if (draft := _draft_skill_file(file_path, self._loader)) is not None:
            return await self._view_draft(file_path, ranges, *draft)
        if prepared is None and lists_from_metadata(self._loader):
            if (published := _published_skill_file(file_path)) is not None:
                return await self._view_published(file_path, ranges, *published)
        if prepared is not None:
            try:
                await self._require_available(prepared, file_path)
            except (CapabilityError, OSError):
                return text_result(_REVOKED)
        return await self._view_on_disk(file_path, ranges)

    async def _view_draft(
        self, file_path: str, ranges: list[int] | None, skill_id: str, rel: str, root: str
    ) -> ToolChunk:
        """A skill version under test, in place of the released one."""
        if (text := draft_file_text(skill_id, rel)) is None:
            return text_result(f"Error: File not found in skill {skill_id}: {rel}")
        content = self._excerpt(text.splitlines(keepends=True), ranges)
        return await self._result(
            os.path.join(root, rel), content, file_path, draft_skill_id=skill_id
        )

    async def _view_published(
        self, file_path: str, ranges: list[int] | None, skill_id: str, rel: str
    ) -> ToolChunk:
        """A released skill's file from the skill store."""
        if not _published_allowed(skill_id, self._allowed_dirs):
            return text_result(_denied(file_path))
        try:
            data = await asyncio.to_thread(_read_published, skill_id, rel, self._user_id)
        except FileNotFoundError:
            return text_result(f"Error: File not found in skill {skill_id}: {rel}")
        except Exception as exc:  # noqa: BLE001
            return text_result(f"Error reading file: {exc}")
        if data is None:
            return text_result(_denied(file_path))
        lines = data.decode("utf-8", errors="replace").splitlines(keepends=True)
        return await self._result(file_path, self._excerpt(lines, ranges), file_path)

    async def _view_on_disk(self, file_path: str, ranges: list[int] | None) -> ToolChunk:
        """A file under one of the allowed directories of this machine."""
        requested = file_path
        real = os.path.realpath(os.path.expanduser(file_path))
        if not os.path.exists(real):
            resolved = _resolve_registered(file_path, self._allowed_dirs) or _resolve_skill_path(
                file_path, self._loader
            )
            if resolved:
                file_path, real = resolved, os.path.realpath(resolved)
        if not any(real.startswith(d + os.sep) or real == d for d in self._allowed()):
            return text_result(_denied(requested))
        try:
            content = self._excerpt(await asyncio.to_thread(_read_lines, real), ranges)
        except Exception as exc:  # noqa: BLE001
            return text_result(f"Error reading file: {exc}")
        return await self._result(real, content, file_path)

    async def _require_available(self, prepared: Any, file_path: str) -> None:
        """Fail when the skill this file belongs to was revoked during the run (desktop)."""
        name = _extract_skill_id_from_skill_file(file_path)
        if name not in prepared.bindings:
            real = os.path.realpath(file_path)
            name = next(
                (
                    bound
                    for bound in prepared.bindings
                    if real.startswith(
                        os.path.realpath(self._loader.get_skill_dir(bound) or "") + os.sep
                    )
                ),
                None,
            )
        if name is not None:
            await asyncio.to_thread(capability_runtime.validate, prepared, only_skill=name)

    def _allowed(self) -> tuple[str, ...]:
        current = tuple(self._allowed_dirs)
        if self._resolved_allowed is None or self._resolved_allowed[0] != current:
            self._resolved_allowed = (current, tuple(os.path.realpath(d) for d in current))
        return self._resolved_allowed[1]

    def _excerpt(self, lines: list[str], ranges: list[int] | None) -> str:
        return adapt_skill_content(_select_lines(lines, ranges), self._user_id)

    async def _result(
        self, real: str, text: str, file_path: str, *, draft_skill_id: str | None = None
    ) -> ToolChunk:
        """The file's text; a SKILL.md also gets what the model needs to run the skill."""
        if os.path.basename(real) != SKILL_MD_NAME:
            return text_result(text)
        texts = [text]
        if local_mode.local_mode_enabled() and "sandbox_get_artifact" in text:
            texts.append(_LOCAL_DELIVERY_NOTE)
        skill_dir = os.path.dirname(real)
        skill_id = draft_skill_id or self._skill_at(skill_dir, file_path)
        if self._loaded_skill_ids is not None and skill_id:
            self._loaded_skill_ids.add(skill_id)
        if any("{baseDir}" in part for part in texts):
            directory = model_facing_skill_dir(skill_id or "", skill_dir).replace("\\", "/")
            texts = [part.replace("{baseDir}", directory) for part in texts]
        if skill_id:
            texts.extend(await self._runtime_notes(skill_id, skill_dir))
        return ToolChunk(content=[TextBlock(type="text", text=part) for part in texts])

    def _skill_at(self, skill_dir: str, file_path: str) -> str | None:
        prepared = getattr(self._loader, "capability_run", None)
        if prepared is None:
            return _extract_skill_id_from_skill_file(file_path)
        return next(
            (
                name
                for name in prepared.bindings
                if os.path.realpath(self._loader.get_skill_dir(name)) == skill_dir
            ),
            None,
        )

    async def _runtime_notes(self, skill_id: str, skill_dir: str) -> list[str]:
        """How to run the skill here and what is appended to it; also logs that it was used."""
        spec = await asyncio.to_thread(self._loader.load_skill_full, skill_id)
        hint = _build_skill_bash_hint(skill_id, skill_dir, spec)
        notes = [hint] if hint else []
        if has_skill_appendix_providers():
            notes += await asyncio.to_thread(
                skill_appendix, skill_id, self._user_question or "", str(self._user_id or "")
            )
        if run_overrides.records_logs():
            prepared = getattr(self._loader, "capability_run", None)
            try:
                log_writer.schedule_skill_call_write(
                    await asyncio.to_thread(
                        _skill_call_record, self._loader, skill_id, spec, prepared
                    )
                )
            except Exception:
                logger.debug("skill view log failed", exc_info=True)
        return notes


def register_view_text_file(
    toolkit: Toolkit,
    allowed_dirs: list[str],
    loader: Any,
    loaded_skill_ids: set[str] | None = None,
    user_id: str | None = None,
    user_question: str = "",
) -> None:
    """Register ``view_text_file``, which reads nothing outside the run's skills."""
    reader = SkillFileReader(
        loader,
        allowed_dirs,
        loaded_skill_ids=loaded_skill_ids,
        user_id=user_id,
        user_question=user_question,
    )

    async def view_text_file(
        file_path: str,
        ranges: list[int] | None = None,
    ) -> ToolChunk:
        """View file content within allowed skill directories."""
        return await reader.view(file_path, ranges)

    toolkit.append(function_tool(view_text_file))

"""Exact string-replacement file edits in the active sandbox."""

from __future__ import annotations

import logging
from typing import Any

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.tools.files.text_match import EditMatchError, apply_edit, unified_diff
from core.agent.tools.results import ToolFailure, answered
from core.agent.tools.workspace_access import WorkspaceAccess, file_mutation_lock
from core.workspace.sandbox import SandboxError
from core.workspace.sandbox.path_rules.resolution import space_metadata
from core.workspace.sandbox.permissions.tickets import PermissionEnforcementError

logger = logging.getLogger(__name__)

_DESCRIPTION = (
    "对文本文件做精确字符串替换。改 ``/myspace/...`` 的文件同一 file_id、\n"
    "下载链接不变。\n\n"
    "- 不要求先 Read；用 Read、Bash 或任何方式看过要改的片段即可。\n"
    "- ``old_string`` 应精确匹配文件内容（不含行号前缀）。精确匹配失败时会\n"
    "  忽略行尾空白与中英文引号/破折号差异再试一次；缩进与换行仍需一致。\n"
    "- 默认 ``replace_all=false`` 时，``old_string`` 必须在文件里唯一出现。\n"
    "  扩大上下文使其唯一；或传 ``replace_all=true`` 替换所有匹配。\n"
    "- 文件的 BOM 与 CRLF/LF 换行风格会原样保留。\n\n"
    "Args:\n"
    "    file_path (`str`): 文件路径。默认相对本次会话的工作目录；仅在用户\n"
    "        要求改其「我的空间」文件时用 ``/myspace/...``。\n"
    "    old_string (`str`): 要被替换的原内容，尽量短但要在文件里唯一。\n"
    "    new_string (`str`): 替换后的新内容。必须与 old_string 不同。\n"
    "    replace_all (`bool`): 默认 false，仅替换唯一匹配；true 则替换全部。\n\n"
    "Returns:\n"
    "    JSON: ``{ok: true, file_path, physical_path, replaced, replace_all,\n"
    "             fuzzy_match, diff, old_size, new_size, persistent, space_type}``\n"
    "    成功；``{error: '...'}`` 失败。\n"
)


async def edit_file(
    access: WorkspaceAccess, file_path: str, old_string: str, new_string: str, replace_all: bool
) -> dict[str, Any]:
    physical = await access.resolve(file_path, write=True)
    if not isinstance(old_string, str) or not isinstance(new_string, str):
        raise ToolFailure("old_string / new_string 必须是字符串")
    if old_string == new_string:
        raise ToolFailure("old_string 与 new_string 相同——这次 Edit 不会改变文件内容")

    async with file_mutation_lock(physical):
        try:
            current = await access.read(physical)
        except PermissionEnforcementError as exc:
            raise ToolFailure(str(exc), blocked=True) from exc
        except (SandboxError, OSError) as exc:
            raise ToolFailure(f"读取文件失败: {exc}") from exc
        try:
            result = apply_edit(current.decode("utf-8"), old_string, new_string, replace_all)
        except UnicodeDecodeError:
            raise ToolFailure("文件不是合法 UTF-8 文本，无法 Edit") from None
        except EditMatchError as exc:
            raise ToolFailure(str(exc)) from exc
        new_bytes = result.new_raw.encode("utf-8")
        await access.write(physical, new_bytes, caller="core.agent.tools.files.edit_tool:Edit")

    return {
        "ok": True,
        "file_path": file_path,
        "physical_path": physical,
        "replaced": result.replaced,
        "replace_all": replace_all,
        "fuzzy_match": result.fuzzy,
        "diff": unified_diff(file_path, result.old_text, result.new_text),
        "old_size": len(current),
        "new_size": len(new_bytes),
        **space_metadata(physical, access.user_id),
    }


def register_edit(toolkit: Toolkit, access: WorkspaceAccess) -> None:
    async def Edit(
        file_path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> ToolChunk:
        return await answered(edit_file(access, file_path, old_string, new_string, replace_all))

    Edit.__doc__ = _DESCRIPTION
    toolkit.append(function_tool(Edit))
    logger.info("[factory] Registered Edit tool (chat_id=%s)", access.chat_id)

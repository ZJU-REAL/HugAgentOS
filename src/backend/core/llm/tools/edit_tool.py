"""Exact string-replacement file edits in the active sandbox."""

from __future__ import annotations

import logging
from typing import Optional

from agentscope.tool import Toolkit, ToolResponse
from core.llm.factory.tools.definitions import function_tool
from core.projects.edition import ProjectScope
from core.sandbox.workspace.resolution import space_metadata

from ._common import (
    make_unified_diff as _make_unified_diff, read_sandbox_or_local_file,
    resolve_authorized_path, resolve_sandbox_session, resp_json, write_sandbox_or_local_file,
)
from ._mutation_queue import file_mutation_lock
from .text_match import EditMatchError, apply_edit

logger = logging.getLogger(__name__)


def register_edit(
    toolkit: Toolkit, *, chat_id: Optional[str] = None, sandbox_session_id: Optional[str] = None,
    user_id: Optional[str] = None, project_folder_name: Optional[str] = None, scope: Optional[ProjectScope] = None,
) -> None:
    _sess = resolve_sandbox_session(sandbox_session_id, chat_id)

    async def Edit(
        file_path: str, old_string: str, new_string: str, replace_all: bool = False,
    ) -> "ToolResponse":  # type: ignore[name-defined]
        from core.config.local_mode import local_mode_enabled as _local_on
        from core.sandbox import SandboxConnectError as _SCE, SandboxError as _SE, get_sandbox_provider as _get_provider
        from core.sandbox.permissions.dispatch_models import PermissionEnforcementError

        physical, err_resp = await resolve_authorized_path(
            file_path, project_folder_name=project_folder_name, scope=scope, user_id=user_id, session_id=_sess, write=True,
        )
        if err_resp is not None or physical is None:
            return err_resp
        if not isinstance(old_string, str) or not isinstance(new_string, str):
            return resp_json({"error": "old_string / new_string 必须是字符串"})
        if old_string == new_string:
            return resp_json({"error": "old_string 与 new_string 相同——这次 Edit 不会改变文件内容"})

        provider, _is_local = _get_provider(), _local_on()
        async with file_mutation_lock(physical):
            try:
                current_bytes = await read_sandbox_or_local_file(provider, _sess, physical, user_id=user_id, is_local=_is_local)
            except PermissionEnforcementError as exc:
                return resp_json({"error": str(exc), "blocked": True})
            except (_SE, _SCE, OSError) as exc:
                return resp_json({"error": f"读取文件失败: {exc}"})
            try:
                current_raw = current_bytes.decode("utf-8")
            except UnicodeDecodeError:
                return resp_json({"error": "文件不是合法 UTF-8 文本，无法 Edit"})
            try:
                result = apply_edit(current_raw, old_string, new_string, replace_all)
            except EditMatchError as exc:
                return resp_json({"error": str(exc)})
            new_bytes = result.new_raw.encode("utf-8")
            if (write_err := await write_sandbox_or_local_file(
                provider, _sess, physical, new_bytes, user_id=user_id, is_local=_is_local, caller_tag="core.llm.tools.edit_tool:Edit",
            )) is not None:
                return write_err

        return resp_json({
            "ok": True, "file_path": file_path, "physical_path": physical,
            "replaced": result.replaced, "replace_all": replace_all, "fuzzy_match": result.fuzzy,
            "diff": _make_unified_diff(file_path, result.old_text, result.new_text),
            "old_size": len(current_bytes), "new_size": len(new_bytes), **space_metadata(physical, user_id),
        })

    Edit.__doc__ = (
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
    toolkit.append(function_tool(Edit))
    logger.info("[factory] Registered Edit tool (chat_id=%s)", chat_id)

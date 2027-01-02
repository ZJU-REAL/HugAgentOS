"""Create or overwrite files in the active sandbox."""

from __future__ import annotations

import logging
import shlex
from typing import Any, Optional

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.tools.files.text_match import unified_diff
from core.agent.tools.results import ToolFailure, answered
from core.agent.tools.sandbox.deliveries import Deliveries, reference_local
from core.agent.tools.workspace_access import WorkspaceAccess, file_mutation_lock
from core.foundation.config import local_mode
from core.workspace import sandbox
from core.workspace.sandbox import SandboxError
from core.workspace.sandbox.path_rules import paths
from core.workspace.sandbox.path_rules.resolution import (
    basename,
    is_myspace_physical,
    parent_dir,
    space_metadata,
)
from core.workspace.sandbox.permissions.tickets import PermissionEnforcementError
from fastapi import HTTPException

logger = logging.getLogger(__name__)
_BINARY_DOC_EXTS = {"docx", "doc", "xlsx", "xls", "pptx", "ppt", "pdf"}

_DESCRIPTION = (
    "创建文件或全量覆盖已存在文件。\n\n"
    "写 ``/myspace/<文件夹>/<文件名>`` 时目录层级会映射到我的空间目录树"
    "（缺失文件夹自动建）。\n\n"
    "只用于新文件或整体重写；小修改优先用 ``Edit``（只发改动片段，比全量重写省 token）。\n\n"
    "Args:\n"
    "    file_path (`str`): 文件路径。默认沙盒 ``/workspace/scratch/<name>``；\n"
    "        仅在用户要求存入其「我的空间」时用 ``/myspace/...``。\n"
    "    content (`str`): 完整文件内容（UTF-8 文本）。\n"
    "    register_as_artifact (`bool`): 默认 false。写在沙盒里又想让用户\n"
    "        能下载该文件时传 true。写入 ``/myspace/`` 后，用户可在网页目录中查看。\n\n"
    "Returns:\n"
    "    JSON: ``{ok: true, type: 'create'|'update', file_path, physical_path,\n"
    "             size, persistent, diff?, artifact?, file_id?, note?}``\n"
    "    成功；``{error: '...'}`` 失败。\n"
    "    ``persistent=true`` 表示文件保存于个人或团队空间；``space_type`` 为 personal/team/temporary。\n"
)


def _require_text_file(file_path: str) -> None:
    name = basename(file_path)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in _BINARY_DOC_EXTS:
        raise ToolFailure(
            f"Write 只能写 UTF-8 纯文本，不能直接生成 .{ext} 二进制文档"
            "（产物会是无法打开的假文档）。请用 Bash 调命令行工具生成"
            "（docx 用 python-docx，xlsx 用 openpyxl，pdf 用 reportlab 等），生成后写到目标目录即可。"
        )


async def _replaced_bytes(access: WorkspaceAccess, physical: str) -> Optional[bytes]:
    """What the file holds now, or None when there is no such file yet."""
    try:
        return await access.read(physical)
    except (FileNotFoundError, SandboxError):
        return None
    except PermissionEnforcementError as exc:
        raise ToolFailure(str(exc), blocked=True) from exc
    except OSError as exc:
        raise ToolFailure(f"读取现有文件失败: {exc}") from exc


async def _make_parent(access: WorkspaceAccess, physical: str) -> None:
    parent = parent_dir(physical)
    if (
        not parent
        or parent == paths.WORKSPACE
        or sandbox.get_sandbox_provider().name == "script_runner"
    ):
        return
    code, _, err = await access.run_script(f"mkdir -p {shlex.quote(parent)}", timeout=10)
    if code != 0:
        raise ToolFailure(f"创建父目录 {parent} 失败: {err}")


async def _deliver(
    access: WorkspaceAccess, file_path: str, physical: str
) -> tuple[dict[str, Any], Optional[str]]:
    """Show the written file to the user; its reference and why its name differs, if it does."""
    deliveries = Deliveries.of_run(
        user_id=access.user_id,
        chat_id=access.chat_id,
        session_id=access.session,
        scope=access.scope,
    )
    is_local = local_mode.local_mode_enabled()
    expected = (HTTPException, OSError, ValueError) if is_local else (SandboxError, HTTPException)
    try:
        if is_local:
            reference = await reference_local(
                physical, scope=access.scope, user_id=access.user_id, session_id=access.session
            )
        else:
            registered = await deliveries.register(physical)
            reference = {k: registered[k] for k in ("file_id", "name", "mime_type", "size", "url")}
    except expected as exc:
        note = (
            "文件已写入，但未交付。请将最终文件保存在当前会话或项目目录内后再 pin。"
            if is_local
            else "文件已写入沙盒，但未交付。"
        )
        raise ToolFailure(str(getattr(exc, "detail", exc)), file_path=file_path, note=note) from exc
    delivered, failed = await deliveries.deliver([reference["file_id"]])
    if failed:
        raise ToolFailure(failed[0]["error"], file_path=file_path, note="文件已写入，但未交付。")
    # The space may already have a file of this name; users see the name it got there.
    reference["name"] = delivered[0]["name"]
    return reference, delivered[0].get("note")


async def write_file(
    access: WorkspaceAccess, file_path: str, content: str, register_as_artifact: bool
) -> dict[str, Any]:
    physical = await access.resolve(file_path, write=True)
    if not isinstance(content, str):
        raise ToolFailure("content 必须是字符串")
    _require_text_file(file_path)

    data = content.encode("utf-8")
    async with file_mutation_lock(physical):
        existing = await _replaced_bytes(access, physical)
        await _make_parent(access, physical)
        await access.write(physical, data, caller="core.agent.tools.files.write_tool:Write")

    reference, note = None, None
    if register_as_artifact and access.user_id:
        if not is_myspace_physical(physical, access.user_id):
            reference, note = await _deliver(access, file_path, physical)

    payload: dict[str, Any] = {
        "ok": True,
        "type": "create" if existing is None else "update",
        "file_path": file_path,
        "physical_path": physical,
        "size": len(data),
        **space_metadata(physical, access.user_id),
    }
    if existing is not None:
        try:
            payload["diff"] = unified_diff(file_path, existing.decode("utf-8"), content)
        except UnicodeDecodeError:
            pass  # a binary file was replaced: there is no text to compare with
    if reference:
        payload.update(artifact=reference, artifacts=[reference], file_id=reference["file_id"])
    if note:
        payload["note"] = note
    return payload


def register_write(toolkit: Toolkit, access: WorkspaceAccess) -> None:
    async def Write(file_path: str, content: str, register_as_artifact: bool = False) -> ToolChunk:
        return await answered(write_file(access, file_path, content, register_as_artifact))

    Write.__doc__ = _DESCRIPTION
    toolkit.append(function_tool(Write))
    logger.info("[factory] Registered Write tool (chat_id=%s)", access.chat_id)

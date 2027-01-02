"""Sandbox artifact staging tools: ``sandbox_put_artifact`` and ``sandbox_get_artifact``."""

from __future__ import annotations

import base64
import logging
from typing import Any

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.tools.results import ToolFailure, answered
from core.agent.tools.sandbox.deliveries import Deliveries, reference_local
from core.agent.tools.workspace_access import WorkspaceAccess
from core.foundation.config import local_mode
from core.foundation.config.settings import settings
from core.foundation.db.threads import run_db
from core.workspace import sandbox
from core.workspace.files.artifacts.generated import resolve_artifact_files
from core.workspace.sandbox import SandboxError, SandboxFileTooLargeError
from core.workspace.sandbox.path_rules.containment import containment_error
from core.workspace.sandbox.path_rules.resolution import to_physical_path, workspace_directory
from fastapi import HTTPException

logger = logging.getLogger(__name__)

_PUT_DESCRIPTION = (
    "把已存在的 artifact（用户上传的、或之前产出的文件）拷贝到沙盒路径，\n"
    "供 Bash/脚本读取处理。\n\n"
    "Args:\n"
    "    artifact_id (`str`): artifact 的 file_id（如 ua_xxx）。必须属于当前用户。\n"
    "    dest_path (`str`): 当前工作目录内的绝对路径或相对路径，\n"
    "        不允许包含 .. 路径段。父目录会自动创建。\n\n"
    "Returns:\n"
    "    JSON: {ok: true, artifact_id, dest_path, size} 成功；\n"
    "    {error: '...'} 失败（artifact 不存在、无权访问、写入失败等）。\n"
    "限制：单个 artifact 最大 10 MB。\n"
)


def session_path(path: str, access: WorkspaceAccess) -> str:
    """The physical path of ``path``, which must lie in the session's own directory."""
    physical = to_physical_path(path, access.user_id, session_id=access.session)
    if error := containment_error(physical, root=workspace_directory(access.session)):
        raise ToolFailure(error)
    return physical


async def stage_artifact(
    access: WorkspaceAccess, artifact_id: str, dest_path: str
) -> dict[str, Any]:
    if not artifact_id or not isinstance(artifact_id, str):
        raise ToolFailure("artifact_id 必须为非空字符串")
    target = session_path(dest_path, access)
    encoded, error = await run_db(resolve_artifact_files, {target: artifact_id}, access.user_id)
    if error:
        raise ToolFailure(error)
    if not encoded:
        raise ToolFailure(f"artifact '{artifact_id}' 解析失败")
    try:
        content = base64.b64decode(encoded[target])
    except Exception as exc:  # noqa: BLE001
        raise ToolFailure(f"artifact 字节解码失败: {exc}") from exc
    try:
        await sandbox.get_sandbox_provider().put_file(
            access.session, target, content, user_id=access.user_id
        )
    except SandboxError as exc:
        raise ToolFailure(str(exc)) from exc
    return {"ok": True, "artifact_id": artifact_id, "dest_path": target, "size": len(content)}


async def _reference_host_file(access: WorkspaceAccess, src_path: str, name: str) -> dict[str, Any]:
    physical = to_physical_path(
        src_path, access.user_id, session_id=access.session, scope=access.scope
    )
    try:
        reference = await reference_local(
            physical,
            scope=access.scope,
            user_id=access.user_id,
            session_id=access.session,
            name=name,
        )
    except (HTTPException, OSError, ValueError) as exc:
        raise ToolFailure(str(getattr(exc, "detail", exc))) from exc
    return {"ok": True, **reference, "artifacts": [reference]}


async def register_artifact(access: WorkspaceAccess, src_path: str, name: str) -> dict[str, Any]:
    if local_mode.local_mode_enabled():
        return await _reference_host_file(access, src_path, name)

    source = session_path(src_path, access)
    deliveries = Deliveries.of_run(
        user_id=access.user_id,
        chat_id=access.chat_id,
        session_id=access.session,
        scope=access.scope,
    )
    try:
        registered = await deliveries.register(source, name)
    except SandboxFileTooLargeError as exc:
        raise ToolFailure(
            f"文件 {source} 过大: {exc.actual_size} bytes > {exc.max_size} bytes",
            code="sandbox_artifact_too_large",
            actual_size=exc.actual_size,
            max_size=exc.max_size,
            suggestion="PDF 请按页拆分为多个文件后逐个交付；其他格式请拆包或降低内容体积。",
        ) from exc
    except SandboxError as exc:
        raise ToolFailure(str(exc)) from exc
    except HTTPException as exc:
        raise ToolFailure(str(exc.detail)) from exc
    reference = {k: registered[k] for k in ("file_id", "name", "url", "mime_type", "size")}
    note = {"note": registered["note"]} if registered.get("note") else {}
    return {"ok": True, **reference, "artifacts": [reference], **note}


def register_sandbox_put_artifact(toolkit: Toolkit, access: WorkspaceAccess) -> None:
    """Stage an artifact into the sandbox filesystem."""
    if not settings.sandbox.enabled:
        return

    async def sandbox_put_artifact(artifact_id: str, dest_path: str) -> ToolChunk:
        return await answered(stage_artifact(access, artifact_id, dest_path))

    sandbox_put_artifact.__doc__ = _PUT_DESCRIPTION
    toolkit.append(function_tool(sandbox_put_artifact))
    logger.info("[factory] Registered sandbox_put_artifact tool (chat_id=%s)", access.chat_id)


def register_sandbox_get_artifact(toolkit: Toolkit, access: WorkspaceAccess) -> None:
    """Read a sandbox file and register it as a downloadable artifact."""
    if not settings.sandbox.enabled:
        return
    max_bytes = settings.sandbox.artifact_max_bytes

    async def sandbox_get_artifact(src_path: str, name: str = "") -> ToolChunk:
        return await answered(register_artifact(access, src_path, name))

    sandbox_get_artifact.__doc__ = (
        "登记文件并返回 file_id。本机文件、空间文件和已交付过的文件都是引用原文件，不产生副本。\n\n"
        "⚠️ **登记 ≠ 交付**：返回的 url 默认对用户隐藏，必须再调\n"
        "`pin_to_workspace(file_ids=[...])` 文件才作为附件出现在对话区；\n"
        "**禁止**把 file_id 或 url 写进正文当下载链接。\n\n"
        "Args:\n"
        "    src_path (`str`): 工作目录内的绝对或相对路径，或当前本机项目中的真实绝对路径。\n"
        "    name (`str`, 可选): 用户面向的文件名。不传则取 src_path 的 basename。\n\n"
        "Returns:\n"
        "    JSON: {ok: true, file_id, name, url, mime_type, size, artifacts: [...]}\n"
        "    或 {error: '...'}。\n"
        f"限制：单文件最大 {max_bytes} bytes（默认 100 MiB，可由 "
        "SANDBOX_ARTIFACT_MAX_BYTES 配置）。超限时不要反复尝试同一文件；"
        "PDF 应按页拆分，其他格式应拆包或降低体积后再逐个登记。\n"
    )
    toolkit.append(function_tool(sandbox_get_artifact))
    logger.info("[factory] Registered sandbox_get_artifact tool (chat_id=%s)", access.chat_id)

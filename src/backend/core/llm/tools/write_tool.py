"""Create or overwrite files in the active sandbox."""

from __future__ import annotations

import asyncio
import logging
import shlex
from typing import Optional

from agentscope.tool import Toolkit, ToolResponse
from fastapi import HTTPException
from core.llm.factory.tools.definitions import function_tool
from core.projects.edition import ProjectScope
from core.sandbox.workspace.paths import WORKSPACE
from core.sandbox.workspace.resolution import basename, is_myspace_physical, parent_dir, space_metadata

from ._common import (
    make_unified_diff as _make_unified_diff, read_sandbox_or_local_file,
    resolve_authorized_path, resolve_sandbox_session, resp_json,
    sandbox_exec_bash, write_sandbox_or_local_file,
)
from .deliveries import Deliveries
from ._mutation_queue import file_mutation_lock

logger = logging.getLogger(__name__)
_BINARY_DOC_EXTS = {"docx", "doc", "xlsx", "xls", "pptx", "ppt", "pdf"}


def register_write(
    toolkit: Toolkit, *, chat_id: Optional[str] = None, sandbox_session_id: Optional[str] = None,
    user_id: Optional[str] = None, project_folder_name: Optional[str] = None, scope: Optional[ProjectScope] = None,
) -> None:
    _sess = resolve_sandbox_session(sandbox_session_id, chat_id)

    async def Write(file_path: str, content: str, register_as_artifact: bool = False) -> "ToolResponse":  # type: ignore[name-defined]
        from core.config.local_mode import local_mode_enabled as _local_on
        from core.sandbox import SandboxError as _SE, get_sandbox_provider as _get_provider
        from core.sandbox.permissions.dispatch_models import PermissionEnforcementError

        physical, err_resp = await resolve_authorized_path(
            file_path, project_folder_name=project_folder_name, scope=scope, user_id=user_id, session_id=_sess, write=True,
        )
        if err_resp is not None or physical is None:
            return err_resp
        if not isinstance(content, str):
            return resp_json({"error": "content 必须是字符串"})

        _ext = basename(file_path).rsplit(".", 1)[-1].lower() if "." in basename(file_path) else ""
        if _ext in _BINARY_DOC_EXTS:
            return resp_json({
                "error": (
                    f"Write 只能写 UTF-8 纯文本，不能直接生成 .{_ext} 二进制文档"
                    "（产物会是无法打开的假文档）。请用 Bash 调命令行工具生成"
                    "（docx 用 python-docx，xlsx 用 openpyxl，pdf 用 reportlab 等），生成后写到目标目录即可。"
                ),
            })

        is_persistent = is_myspace_physical(physical, user_id)
        _is_local = _local_on()
        async with file_mutation_lock(physical):
            provider = _get_provider()
            try:
                existing = await read_sandbox_or_local_file(provider, _sess, physical, user_id=user_id, is_local=_is_local)
            except (FileNotFoundError, _SE):
                existing = None
            except PermissionEnforcementError as exc:
                return resp_json({"error": str(exc), "blocked": True})
            except OSError as exc:
                return resp_json({"error": f"读取现有文件失败: {exc}"})

            is_update = existing is not None
            original_text: Optional[str] = None
            if existing is not None:
                try:
                    original_text = existing.decode("utf-8")
                except UnicodeDecodeError:
                    original_text = None

            pd = parent_dir(physical)
            if pd and pd != WORKSPACE and provider.name != "script_runner":
                mk_exit, _, mk_err = await sandbox_exec_bash(f"mkdir -p {shlex.quote(pd)}", chat_id=_sess, user_id=user_id, timeout=10)
                if mk_exit != 0:
                    return resp_json({"error": f"创建父目录 {pd} 失败: {mk_err}"})

            new_bytes = content.encode("utf-8")
            if (write_err := await write_sandbox_or_local_file(
                provider, _sess, physical, new_bytes, user_id=user_id, is_local=_is_local, caller_tag="core.llm.tools.write_tool:Write",
            )) is not None:
                return write_err

        artifact_ref: Optional[dict] = None
        note: Optional[str] = None
        if register_as_artifact and user_id and not is_persistent:
            deliveries = Deliveries.of_run(user_id=user_id, chat_id=chat_id, session_id=_sess, scope=scope)
            if _is_local:
                from core.files.artifacts.local_reference import reference_local_file

                try:
                    ref = await asyncio.to_thread(
                        reference_local_file, physical, scope=scope, user_id=user_id, session_id=_sess,
                    )
                    artifact_ref = {**{k: ref[k] for k in ("file_id", "name", "mime_type", "size")}, "url": f"/files/{ref['file_id']}"}
                except (HTTPException, OSError, ValueError) as exc:
                    return resp_json({
                        "error": str(getattr(exc, "detail", exc)), "file_path": file_path,
                        "note": "文件已写入，但未交付。请将最终文件保存在当前会话或项目目录内后再 pin。",
                    })
            else:
                try:
                    artifact_ref = await deliveries.register(physical)
                except (_SE, HTTPException) as exc:
                    return resp_json({
                        "error": str(getattr(exc, "detail", exc)), "file_path": file_path,
                        "note": "文件已写入沙盒，但未交付。",
                    })
                artifact_ref = {k: artifact_ref[k] for k in ("file_id", "name", "mime_type", "size", "url")}
            delivered, failed = await deliveries.deliver([artifact_ref["file_id"]])
            if failed:
                return resp_json({"error": failed[0]["error"], "file_path": file_path, "note": "文件已写入，但未交付。"})
            # The space may already have a file of this name; users see the name it got there.
            artifact_ref["name"] = delivered[0]["name"]
            note = delivered[0].get("note")

        payload: dict = {
            "ok": True, "type": "update" if is_update else "create", "file_path": file_path,
            "physical_path": physical, "size": len(new_bytes), **space_metadata(physical, user_id),
        }
        if original_text is not None:
            payload["diff"] = _make_unified_diff(file_path, original_text, content)
        if artifact_ref:
            payload.update({"artifact": artifact_ref, "artifacts": [artifact_ref], "file_id": artifact_ref.get("file_id")})
        if note:
            payload["note"] = note
        return resp_json(payload)

    Write.__doc__ = (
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
    toolkit.append(function_tool(Write))
    logger.info("[factory] Registered Write tool (chat_id=%s)", chat_id)

"""pin_to_workspace tool — pins agent-generated files as MySpace deliverables."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional, TYPE_CHECKING

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk

from core.llm.factory.tools.definitions import function_tool
from core.llm.tools._tool_helpers import resp_json

if TYPE_CHECKING:
    from core.projects.edition import ProjectScope

logger = logging.getLogger(__name__)


def register_pin_to_workspace(
    toolkit: Toolkit, *, scope: Optional["ProjectScope"] = None, sandbox_session_id: Optional[str] = None,
) -> None:
    """Register the ``pin_to_workspace`` tool."""
    from core.projects.edition import ProjectScope  # noqa: F401

    async def pin_to_workspace(file_ids: list[str] = [], file_paths: list[str] = []) -> ToolChunk:
        """把文件交付到对话区——**唯一**让用户看到文件的方式。

        凡用户要求生成/导出文件（文档、图片、PPT、Excel、PDF、CSV、压缩包、音视频、
        任何二进制产物），生成完**必须**调本工具收尾：没 pin = 用户看不到。纯文字
        回答不调。

        **一次传完所有产物**：``pin_to_workspace(file_ids=["fid_a","fid_b","fid_c"])``，
        不要分多次；单个也传列表。中间稿（编辑链里的临时文件、调试草图）不要 pin。
        重复调用会累加、已 pin 的自动去重，个别 ID 失败不影响其余文件交付。

        **本机模式**：直接用 ``file_paths=["项目内相对路径或绝对路径"]`` 交付已生成的文件，无需先调用 sandbox_get_artifact。
        项目和当前会话工作目录文件均展示原文件引用，不复制文件内容。
        已绑定项目时相对路径以项目目录为准，交付会话文件请传绝对路径。
        其他模式用 ``file_ids``，不要把路径放进 ID 列表。ID 来源：
        沙盒文件先 ``sandbox_get_artifact`` 登记；word/ppt/excel/pdf-cli 直接返回；空间文件同样通过 ``sandbox_get_artifact`` 登记。

        Args:
            file_ids (`List[str]`):
                artifact 文件 ID 列表，取自前面工具返回的 ``file_id``，或用户上传
                文件的 ``ua_*`` ID。只 pin 一个也要传列表（``["fid_xxx"]``）。

            file_paths (`List[str]`): 本机项目或当前会话工作目录内的文件路径列表。仅本机模式可用，与 file_ids 可同时传入。

        Returns:
            JSON: ``{ok, pinned: [{file_id, name, already_pinned}], failed: [{file_id, error}], pinned_count}``。
            ``ok=false`` 表示本次没有成功交付文件；部分失败见 ``failed``。
            ``space_failed`` 表示文件已交付到对话、但没能存进用户空间（如空间已满），需如实告知用户。
        """
        from core.files.artifacts.store import get_artifact
        from core.infra.logging import chat_id_var, user_id_var
        from core.llm.runtime import workspace as _workspace

        _workspace.mark_active()
        if isinstance(file_ids, str):
            raw_ids: list[Any] = [file_ids]
        elif isinstance(file_ids, list):
            raw_ids = list(file_ids)
        else:
            return resp_json({"ok": False, "error": "file_ids 必须是字符串列表"})
        if not raw_ids and not file_paths:
            return resp_json({"ok": False, "error": "file_ids 不能为空列表"})

        pinned_results: list[Dict[str, Any]] = []
        failed_results: list[Dict[str, Any]] = []
        to_persist: list[Dict[str, Any]] = []

        if file_paths:
            from core.files.artifacts.local_reference import project_file_path, reference_local_file
            from fastapi import HTTPException

            paths = file_paths if isinstance(file_paths, list) else [file_paths]
            prepared_paths: set[str] = set()
            for path in paths:
                if not isinstance(path, str) or not path.strip():
                    failed_results.append({"path": str(path), "error": "文件路径必须是非空字符串"})
                    continue
                try:
                    physical = project_file_path(path, scope, user_id_var.get(), sandbox_session_id or chat_id_var.get())
                    if physical in prepared_paths:
                        continue
                    item = await asyncio.to_thread(
                        reference_local_file, physical, scope=scope,
                        user_id=user_id_var.get() or "", session_id=sandbox_session_id or chat_id_var.get(),
                    )
                    raw_ids.append(item["file_id"])
                    prepared_paths.add(physical)
                except (HTTPException, OSError, ValueError) as exc:
                    failed_results.append({"path": path, "error": str(getattr(exc, "detail", exc))})

        processed_ids: set[str] = set()
        for raw in raw_ids:
            fid = str(raw or "").strip() if isinstance(raw, str) else ""
            if not fid:
                failed_results.append({"file_id": str(raw), "error": "file_id 为空或非字符串"})
                continue
            if fid in processed_ids:
                continue
            processed_ids.add(fid)
            try:
                item = get_artifact(fid)
            except Exception as exc:
                logger.warning("pin_to_workspace: get_artifact(%s) failed: %s", fid, exc)
                item = None
            if not item:
                failed_results.append({"file_id": fid, "error": f"artifact {fid} 不存在或无权访问"})
                continue
            meta = item.get("metadata") or {}
            if meta.get("source") == "local_project_reference" and meta.get("user_id") != user_id_var.get():
                failed_results.append({"file_id": fid, "error": "无权访问本机项目文件"})
                continue
            pinned_results.append({
                "file_id": fid, "name": item.get("name"), "already_pinned": fid in _workspace.get_pinned_file_ids(),
            })
            to_persist.append({
                "file_id": fid, "name": item.get("name"), "mime_type": item.get("mime_type"),
                "size": item.get("size"), "storage_key": item.get("storage_key"), "url": f"/files/{fid}",
                "tool_name": "pin_to_workspace", "src_path": meta.get("src_path"), "local_path": item.get("path"),
            })

        space_failures: list[Dict[str, Any]] = []
        try:
            _uid, _cid = user_id_var.get() or "", chat_id_var.get() or ""
            if _uid and to_persist:
                from core.db.threads import run_in_session
                from core.files.artifacts.service import copy_deliverables_to_space, persist_artifacts

                inserted = await run_in_session(persist_artifacts, _uid, _cid or None, to_persist, scope=scope, strict=True)
                if inserted:
                    try:
                        space_failures = await run_in_session(copy_deliverables_to_space, _uid, inserted, scope=scope)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("pin_to_workspace: space copy failed (%s)", type(exc).__name__)
                        space_failures = [{"file_id": i["file_id"], "error": "保存到空间失败"} for i in inserted]
        except Exception as exc:  # noqa: BLE001
            from fastapi import HTTPException

            logger.warning("pin_to_workspace: eager DB persist failed (%s)", type(exc).__name__)
            message = exc.detail if isinstance(exc, HTTPException) else "文件保存失败，请稍后重试"
            failed_results.extend({"file_id": i["file_id"], "error": message} for i in to_persist)
            pinned_results = []
        else:
            for item in to_persist:
                _workspace.pin(
                    file_id=item["file_id"], name=item.get("name"), mime_type=item.get("mime_type"),
                    size=item.get("size"), url=item.get("url"), by_agent=True,
                )

        result: Dict[str, Any] = {
            "ok": bool(pinned_results), "pinned": pinned_results, "pinned_count": len(_workspace.get_pinned_file_ids()),
        }
        if failed_results:
            result["failed"] = failed_results
        if space_failures:
            result["space_failed"] = space_failures
        return resp_json(result)

    from core.sandbox.constants import READ
    from core.sandbox.permissions.dispatch_models import ToolPermissionSpec
    from core.sandbox.permissions.tool_specs import local_path_tool

    def resolve_pin_paths(args, runtime):
        from core.files.artifacts.local_reference import project_file_path

        paths = args.get("file_paths") or []
        if isinstance(paths, str):
            paths = [paths]
        intents = []
        resolver = local_path_tool("path", READ, tool_name="pin_to_workspace").resolver
        for path in paths:
            if isinstance(path, str) and path.strip():
                physical = project_file_path(
                    path, scope, runtime.user_id, sandbox_session_id or runtime.sandbox_session_id or runtime.chat_id,
                )
                intents.extend(resolver({"path": physical}, runtime))
        return intents

    toolkit.append(function_tool(pin_to_workspace, dispatch_spec=ToolPermissionSpec("local-project-pin-paths", resolve_pin_paths)))
    logger.info("[factory] Registered pin_to_workspace tool")


__all__ = ["register_pin_to_workspace"]

"""pin_to_workspace tool — pins agent-generated files as MySpace deliverables."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.loop import pinned_files
from core.agent.tools.results import resp_json
from core.agent.tools.sandbox.deliveries import Deliveries, reference_local
from core.foundation.config import local_mode
from core.workspace.files.artifacts.local_reference import project_file_path
from core.workspace.projects.edition import ProjectScope
from core.workspace.sandbox import SandboxError
from core.workspace.sandbox.constants import READ
from core.workspace.sandbox.path_rules.containment import containment_error
from core.workspace.sandbox.path_rules.resolution import to_physical_path, workspace_directory
from core.workspace.sandbox.permissions.tickets import ToolPermissionSpec
from core.workspace.sandbox.permissions.tool_specs import local_path_tool
from fastapi import HTTPException

logger = logging.getLogger(__name__)


async def _reference_host_path(path: str, run: Deliveries) -> str:
    physical = project_file_path(path, run.scope, run.user_id, run.session_id)
    item = await reference_local(
        physical, scope=run.scope, user_id=run.user_id, session_id=run.session_id
    )
    return item["file_id"]


async def _register_sandbox_path(path: str, run: Deliveries) -> str:
    physical = to_physical_path(path, run.user_id, session_id=run.session_id)
    if error := containment_error(physical, root=workspace_directory(run.session_id)):
        raise ValueError(error)
    return (await run.register(physical))["file_id"]


async def _deliver(ids: list[Any], paths: list[str], run: Deliveries) -> dict[str, Any]:
    """Put the named files in front of the user; one bad entry never holds back the others."""
    failed: list[Dict[str, Any]] = [
        {"file_id": str(raw), "error": "file_id 为空或非字符串"}
        for raw in ids
        if not isinstance(raw, str) or not raw.strip()
    ]
    file_ids = [raw.strip() for raw in ids if isinstance(raw, str) and raw.strip()]
    is_local = local_mode.local_mode_enabled()
    reference = _reference_host_path if is_local else _register_sandbox_path
    for path in dict.fromkeys(paths):
        if not path.strip():
            failed.append({"path": path, "error": "文件路径必须是非空字符串"})
            continue
        try:
            file_ids.append(await reference(path, run))
        except (HTTPException, SandboxError, OSError, ValueError) as exc:
            failed.append({"path": path, "error": str(getattr(exc, "detail", exc))})

    delivered, undelivered = await run.deliver(file_ids, by_agent=True)
    failed.extend(undelivered)
    shown = ("file_id", "name", "already_pinned", "sandbox_path", "note")
    result: Dict[str, Any] = {
        "ok": bool(delivered),
        "pinned": [{k: item[k] for k in shown if item.get(k) is not None} for item in delivered],
        "pinned_count": len(pinned_files.get_pinned_file_ids()),
    }
    if failed:
        result["failed"] = failed
    return result


def _path_permission(
    scope: Optional[ProjectScope], sandbox_session_id: Optional[str]
) -> ToolPermissionSpec:
    """Delivering a file by path needs read access to it, like any tool that opens it."""
    resolver = local_path_tool("path", READ, tool_name="pin_to_workspace").resolver

    def resolve(args, runtime):
        paths = args.get("file_paths") or []
        intents = []
        for path in [paths] if isinstance(paths, str) else paths:
            if isinstance(path, str) and path.strip():
                session = sandbox_session_id or runtime.sandbox_session_id or runtime.chat_id
                physical = project_file_path(path, scope, runtime.user_id, session)
                intents.extend(resolver({"path": physical}, runtime))
        return intents

    return ToolPermissionSpec("local-project-pin-paths", resolve)


def register_pin_to_workspace(
    toolkit: Toolkit,
    *,
    scope: Optional[ProjectScope] = None,
    sandbox_session_id: Optional[str] = None,
) -> None:
    async def pin_to_workspace(file_ids: list[str] = [], file_paths: list[str] = []) -> ToolChunk:
        """把文件交付到对话区——**唯一**让用户看到文件的方式。

        凡用户要求生成/导出文件（文档、图片、PPT、Excel、PDF、CSV、压缩包、音视频、
        任何二进制产物），生成完**必须**调本工具收尾：没 pin = 用户看不到。纯文字
        回答不调。

        **一次传完所有产物**：``pin_to_workspace(file_ids=["fid_a","fid_b","fid_c"])``，
        不要分多次；单个也传列表。中间稿（编辑链里的临时文件、调试草图）不要 pin。
        重复调用会累加、已 pin 的自动去重，个别 ID 失败不影响其余文件交付。

        **交付后只有一份文件**：文件会放进用户的空间（项目会话则是项目目录），返回的
        ``sandbox_path`` 就是它的位置，沙盒原路径变成指向它的链接。之后要修改，直接改其中
        任一路径即可，用户打开原有附件看到的就是最新内容，不必重新登记或再次 pin。
        要保留旧版时，先另存为新文件再改，然后交付新文件。
        新生成的文件写在 ``/workspace/scratch/``，由本工具放进空间；不要自己写到 ``/myspace/``，
        那里的同名文件是用户已有的，会被覆盖。只有用户要求修改某个空间文件时才直接改它。

        **按路径交付**：用 ``file_paths=["相对路径或绝对路径"]`` 直接交付已生成的文件，无需先调用 sandbox_get_artifact。
        本机项目和当前会话工作目录文件均展示原文件引用，不复制文件内容。
        已绑定项目时相对路径以项目目录为准，交付会话文件请传绝对路径。
        已有文件 ID 时用 ``file_ids``，不要把路径放进 ID 列表。ID 来源：
        沙盒文件先 ``sandbox_get_artifact`` 登记；word/ppt/excel/pdf-cli 直接返回；空间文件同样通过 ``sandbox_get_artifact`` 登记。

        Args:
            file_ids (`List[str]`):
                artifact 文件 ID 列表，取自前面工具返回的 ``file_id``，或用户上传
                文件的 ``ua_*`` ID。只 pin 一个也要传列表（``["fid_xxx"]``）。

            file_paths (`List[str]`): 沙盒或本机工作目录、空间或项目内的文件路径列表，与 file_ids 可同时传入。

        Returns:
            JSON: ``{ok, pinned: [{file_id, name, already_pinned, sandbox_path?}], failed: [{file_id, error}], pinned_count}``。
            ``ok=false`` 表示本次没有成功交付文件；部分失败见 ``failed``。
            ``name`` 是文件在空间里的实际名字，重名时会带编号并附 ``note``；告诉用户时用这个名字。
            空间已满等原因会使交付失败，需如实告知用户。
        """
        pinned_files.mark_active()
        if not isinstance(file_ids, (str, list)):
            return resp_json({"ok": False, "error": "file_ids 必须是字符串列表"})
        if not file_ids and not file_paths and not isinstance(file_ids, str):
            return resp_json({"ok": False, "error": "file_ids 不能为空列表"})
        ids = [file_ids] if isinstance(file_ids, str) else list(file_ids)
        paths = file_paths if isinstance(file_paths, list) else [file_paths]
        run = Deliveries.of_run(session_id=sandbox_session_id, scope=scope)
        return resp_json(await _deliver(ids, [str(path) for path in paths], run))

    toolkit.append(
        function_tool(pin_to_workspace, dispatch_spec=_path_permission(scope, sandbox_session_id))
    )
    logger.info("[factory] Registered pin_to_workspace tool")

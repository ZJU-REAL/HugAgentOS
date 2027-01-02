"""Canonical instruction reads for project chats; writes only during initialization."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Optional

from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.tools.results import resp_json
from core.foundation.auth.edition import resolve_project_permission
from core.foundation.db import engine
from core.foundation.db.models import Project
from core.workspace.files.edition import context_directory
from core.workspace.projects.instructions import (
    ProjectInstructionsService,
    read_authorized_project_instructions,
)
from core.workspace.sandbox.constants import OP_EDIT, READ, WRITE
from core.workspace.sandbox.permissions.tickets import require_local_path_permission
from core.workspace.sandbox.permissions.tool_specs import local_path_tool
from fastapi import HTTPException


def project_instruction_path(project_ctx: dict) -> str:
    """Resolve the displayed and governed root file for this project."""
    if project_ctx.get("project_is_local"):
        root = project_ctx.get("project_local_path")
        return f"{root.rstrip('/')}/AGENTS.md" if root else ""
    directory = context_directory(project_ctx)
    if directory:
        return f"{directory.removeprefix('/workspace').rstrip('/')}/AGENTS.md"
    folder = project_ctx.get("project_folder_name")
    return f"/myspace/{folder}/AGENTS.md" if folder else ""


@dataclass(frozen=True)
class _InstructionFile:
    """The root AGENTS.md of the chat's project, as one user may read or write it."""

    project_id: str
    user_id: str
    path: str
    is_local: bool

    def _read(self) -> dict[str, Any]:
        return read_authorized_project_instructions(self.project_id, self.user_id)

    def _write(self, content: str, revision: str) -> dict[str, Any]:
        with engine.SessionLocal() as db:
            project = (
                db.query(Project)
                .filter(Project.project_id == self.project_id, Project.deleted_at.is_(None))
                .first()
            )
            level = project and resolve_project_permission(db, self.user_id, project)
            if level not in ("admin", "edit"):
                raise HTTPException(403, "项目不存在或已失去编辑权限")
            if not revision:
                raise HTTPException(409, "先调用 read_project_instructions 获取最新 revision")
            service = ProjectInstructionsService(db)
            service.write(project, self.user_id, content, expected_revision=revision)
            db.commit()
            return service.read(project)

    async def read(self) -> dict[str, Any]:
        if self.is_local:
            require_local_path_permission(self.path, "read")
        return {"ok": True, "path": self.path, **await asyncio.to_thread(self._read)}

    async def write(self, content: str, revision: str) -> dict[str, Any]:
        if self.is_local:
            require_local_path_permission(self.path, "write")
        saved = await asyncio.to_thread(self._write, content, revision)
        return {"ok": True, "path": self.path, **saved}


async def _answer(work: Awaitable[dict[str, Any]]) -> ToolChunk:
    try:
        return resp_json(await work)
    except HTTPException as exc:
        return resp_json({"ok": False, "error": exc.detail, "status": exc.status_code})


def register_project_instruction_tools(
    toolkit,
    *,
    project_id: str,
    user_id: str,
    local_path: Optional[str] = None,
    instruction_path: Optional[str] = None,
    allow_write: bool = True,
) -> None:
    target = instruction_path or (
        f"{local_path.rstrip('/')}/AGENTS.md" if local_path else "/myspace/AGENTS.md"
    )
    file = _InstructionFile(project_id, user_id, target, is_local=bool(local_path))

    async def read_project_instructions():
        """读取当前项目根 AGENTS.md 的最新持久内容及 instructions_revision。
        项目规则以本工具返回的最新持久内容为准；历史消息和沙箱副本可能过期。
        初始化前、保存前和保存后均用本工具核验。
        """
        return await _answer(file.read())

    async def save_project_instructions(content: str, expected_revision: str):
        """将完整 Markdown 持久保存到当前项目根 AGENTS.md 并读回。
        仅能修改当前项目的这一个文件，本地、个人、组织项目使用同一入口。
        Args:
            content: 完整的新指令，UTF-8 不超过 32 KiB。
            expected_revision: 最近一次 read_project_instructions 返回的 instructions_revision。
        版本冲突时必须重新读取并合并，不能盲目覆盖。失败不能宣称已同步。
        """
        return await _answer(file.write(content, expected_revision))

    toolkit.append(
        function_tool(
            read_project_instructions,
            dispatch_spec=local_path_tool(
                "file_path", READ, tool_name="read_project_instructions", default_path=target
            ),
        )
    )
    if not allow_write:
        return
    toolkit.append(
        function_tool(
            save_project_instructions,
            dispatch_spec=local_path_tool(
                "file_path",
                WRITE,
                tool_name="save_project_instructions",
                default_path=target,
                myspace_op=OP_EDIT,
            ),
        )
    )

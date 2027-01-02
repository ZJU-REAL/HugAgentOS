"""Sandbox-backed agent tools: Bash + process controls."""

from __future__ import annotations

import asyncio
import logging
import os  # noqa: F401 - unused here; the hugagent_agent version of this file reads os.name
import re
import shlex
from dataclasses import asdict, dataclass
from typing import Any, Optional

import core.workspace.sandbox.path_rules.desktop as desktop_paths
from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.loop.pinned_files import mark_commands_ran
from core.agent.tools.results import ToolFailure, answered
from core.agent.tools.workspace_access import WorkspaceAccess
from core.foundation.config import local_mode
from core.foundation.config.settings import settings
from core.foundation.harness.registry.evaluation import is_evaluation_session
from core.foundation.harness.run_overrides import records_logs
from core.workspace import sandbox
from core.workspace.files.edition import command_instructions, project_directory
from core.workspace.sandbox import ProcessRequest, SandboxError
from core.workspace.sandbox.commands import runtime as commands
from core.workspace.sandbox.commands import store as command_records
from core.workspace.sandbox.path_rules import paths
from core.workspace.sandbox.path_rules.resolution import current_rules, workspace_directory
from core.workspace.sandbox.permissions.tickets import (
    LocalConfinementUnavailableError,
    PermissionEnforcementError,
    authorized_local_command,
)
from fastapi import HTTPException

logger = logging.getLogger(__name__)
_PAT_URL_RE = re.compile(r"PAT_AUTHORIZATION_URL=(\S+)")

_BASH_USAGE = (
    "Args:\n"
    "    command (`str`): 完整 shell 命令字符串。可以包含管道、重定向、\n"
    "        here-doc、命令链 (&&, ;, ||) 等任意 Bash 语法。\n"
    "    yield_time_ms (`int`): 首次等待毫秒数，默认 60000，范围 250–60000。等待到期不会杀进程。\n"
    "    run_in_background (`bool`): 立即转后台，默认 false；前台等待到期仍运行也自动转后台。\n"
    "    timeout (`int`, 可选): 显式命令执行期限（秒）。默认不设置；不再有 120 秒硬上限。\n\n"
    "Returns:\n"
    "    JSON: {stdout, stderr, exit_code, execution_time_ms, status, session_id}。\n"
    "    status=running 时已交给后台管理；完成后自动通知。继续独立工作，不要轮询或重启命令。没有独立工作时结束本次回复，等待完成事件唤醒。\n"
    "    只有 exited 且 exit_code=0 才表示执行成功。当前为非交互执行，stdin 关闭，不提供 PTY。\n"
    "    或失败时 {error, exit_code: -1}。\n"
)
_WRITE_STDIN_DESCRIPTION = (
    "按需读取 Bash 新增输出、短时等待或取消；不会重新执行命令。后台完成会自动通知，不要循环调用本工具或用 sleep 等待。\n\n"
    "Args:\n"
    "    session_id (`str`): Bash 返回的进程会话 ID，不是对话 ID。\n"
    "    chars (`str`): 空字符串表示等待；\\u0003 表示 Ctrl+C 中断。非 PTY 模式不接受其它输入。\n"
    "    yield_time_ms (`int`): 按需短读的等待毫秒数，默认 0，最多 3000。完成通知由后端负责，不要主动等待或循环读取。\n\n"
    "Returns:\n"
    "    JSON: {stdout, stderr, exit_code, execution_time_ms, status, session_id}；输出仅含新增内容。\n"
    "    running 表示继续运行；exited 时检查 exit_code 和 error。\n"
)


def _detect_dws_pat_authorization(exit_code: int, stdout: str, stderr: str) -> Optional[dict]:
    """Detect a dws PAT per-scope authorization interception and return a structured hint."""
    if not (m := _PAT_URL_RE.search(f"{stdout or ''}\n{stderr or ''}")):
        return None
    return {
        "authorization_url": m.group(1).rstrip(".,;"),
        "exit_code": exit_code,
        "reason": "dingtalk_pat_consent_required",
    }


def _finished(payload: dict[str, Any]) -> dict[str, Any]:
    """An ended command's result, with what to do when DingTalk stopped it for consent."""
    if pat := _detect_dws_pat_authorization(
        payload.get("exit_code"), payload.get("stdout", ""), payload.get("stderr", "")
    ):
        payload["dingtalk_pat_authorization"] = pat
        payload["note"] = (
            "钉钉需要逐项授权（PAT）：把下面的授权链接原样发给用户，请其在钉钉中"
            "点击同意授权后，再重试刚才的 dws 命令。不要绕过授权或改用其它方式。\n"
            f"授权链接：{pat['authorization_url']}"
        )
    return payload


async def _confine(authorization: Any) -> Any:
    """How the operating system boxes in a command that runs on the host itself."""
    try:
        launch = await asyncio.to_thread(authorization.confine)
    except LocalConfinementUnavailableError as exc:
        raise ToolFailure(str(exc), exit_code=-1, blocked=True, sandbox_unavailable=True) from exc
    logger.info(
        "[local-exec] preset=%s sandbox=%s",
        authorization.approval_mode,
        launch.backend if launch else "未启用（用户选择的权限档）",
    )
    return launch


@dataclass(frozen=True)
class ShellSession:
    """The commands of one run: started in its sandbox session, kept as its command records."""

    access: WorkspaceAccess
    # The skill loader, whose frozen capability run (desktop) a command executes under.
    loader: Any = None
    source_run_id: Optional[str] = None

    def bash_description(self) -> str:
        """The Bash tool's text: where commands run differs by device, session and project."""
        access, rules = self.access, current_rules()
        located = {"scope": access.scope} if rules is desktop_paths else {}
        where = rules.bash_workspace_instructions(paths.WORKSPACE, access.session, **located)
        return where + _BASH_USAGE + command_instructions(access.scope)

    @staticmethod
    def write_stdin_description() -> str:
        return _WRITE_STDIN_DESCRIPTION

    def _request(self, command: str, timeout: Optional[int], launch: Any) -> ProcessRequest:
        access = self.access
        capability_run = getattr(self.loader, "capability_run", None)
        on_host = local_mode.local_mode_enabled() and not is_evaluation_session(access.session)
        return ProcessRequest(
            script_content=command,
            script_name="_bash.sh",
            capability_run_id=getattr(capability_run, "run_id", None),
            capability_scope=getattr(capability_run, "scope_id", ""),
            language="bash",
            timeout=timeout,
            session_id=access.session,
            user_id=access.user_id,
            sandbox_launch=launch,
            cwd=workspace_directory(access.session, scope=access.scope) if on_host else None,
        )

    async def run(
        self,
        command: str,
        timeout: Optional[int] = None,
        yield_time_ms: int = 60000,
        run_in_background: bool = False,
    ) -> dict[str, Any]:
        await self.access.require_scope()
        command = (command or "").strip()
        if not command:
            raise ToolFailure("command 不能为空")
        try:
            authorization = authorized_local_command(command)
        except PermissionEnforcementError as exc:
            raise ToolFailure(str(exc), exit_code=-1, blocked=True) from exc

        mark_commands_ran()
        provider = sandbox.get_sandbox_provider()
        launch = None
        if authorization is not None and provider.runs_on_host:
            launch = await _confine(authorization)
        if root := project_directory(self.access.scope):
            command = f"cd {shlex.quote(root)} && " + command
        if timeout is not None and timeout <= 0:
            raise ToolFailure("timeout 必须为正数；省略表示不设置命令执行期限。")

        request = self._request(command, timeout, launch)
        try:
            if not records_logs():
                result = await provider.run_to_completion(request)
                return _finished({**asdict(result), "status": "exited"})
            payload = await commands.runtime.start(
                provider,
                request,
                chat_id=self.access.chat_id,
                source_run_id=self.source_run_id,
                background=run_in_background,
                yield_time_ms=yield_time_ms,
            )
        except HTTPException as exc:
            raise ToolFailure(exc.detail, status=exc.status_code) from exc
        except SandboxError as exc:
            raise ToolFailure(str(exc), exit_code=-1) from exc
        return payload if payload.get("status") == "running" else _finished(payload)

    async def write_stdin(
        self, session_id: str, chars: str = "", yield_time_ms: int = 0
    ) -> dict[str, Any]:
        owner = (self.access.user_id, self.access.session)
        task = await asyncio.to_thread(command_records.resolve_id, session_id, *owner)
        if chars not in ("", "\x03"):
            raise ToolFailure("stdin is closed; use empty input or Ctrl+C")
        if chars:
            await commands.runtime.cancel(task, *owner)
        else:
            await commands.runtime.wait(task, *owner, max(0, min(yield_time_ms, 3000)))
        return _finished(await asyncio.to_thread(command_records.read, task, *owner))

    async def adopt(self, session_id: str) -> dict[str, Any]:
        return await commands.runtime.adopt(
            sandbox.get_sandbox_provider(),
            session_id,
            user_id=self.access.user_id,
            session_id=self.access.session,
            chat_id=self.access.chat_id,
            source_run_id=self.source_run_id,
        )

    async def list_processes(self) -> dict[str, Any]:
        owned = await asyncio.to_thread(
            command_records.list_owned, self.access.user_id, self.access.chat_id
        )
        return {"tasks": owned}


def register_bash(
    toolkit: Toolkit,
    access: WorkspaceAccess,
    *,
    loader: Any,
    source_run_id: Optional[str] = None,
) -> None:
    """Register the generic ``Bash`` tool and companion process-control tools."""
    if not settings.sandbox.enabled:
        return
    shell = ShellSession(access, loader, source_run_id)

    async def Bash(
        command: str,
        timeout: int | None = None,
        yield_time_ms: int = 60000,
        run_in_background: bool = False,
    ) -> ToolChunk:
        return await answered(shell.run(command, timeout, yield_time_ms, run_in_background))

    async def write_stdin(session_id: str, chars: str = "", yield_time_ms: int = 0) -> ToolChunk:
        return await answered(shell.write_stdin(session_id, chars, yield_time_ms))

    async def background_process(session_id: str) -> ToolChunk:
        """Adopt an existing Bash process without executing the command again."""
        return await answered(shell.adopt(session_id))

    async def list_processes() -> ToolChunk:
        """List this user's command tasks in the current chat."""
        return await answered(shell.list_processes())

    Bash.__doc__ = shell.bash_description()
    write_stdin.__doc__ = shell.write_stdin_description()
    for tool in (background_process, list_processes, write_stdin, Bash):
        toolkit.append(function_tool(tool))
    logger.info("[factory] Registered Bash tool (chat_id=%s)", access.chat_id)

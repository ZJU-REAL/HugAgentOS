"""Sandbox-backed agent tools: Bash + process controls."""

from __future__ import annotations

import asyncio
import logging
import os  # noqa: F401 - unused here; the hugagent_agent version of this file reads os.name
import re as _re
from dataclasses import asdict
from typing import Any, Optional

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk

from core.llm.factory.tools.definitions import function_tool
from core.llm.tools._common import resolve_sandbox_session
from core.llm.tools._tool_helpers import resp_json as _resp_json
from .sandbox_artifact_tools import _sandbox_enabled, register_sandbox_get_artifact, register_sandbox_put_artifact

logger = logging.getLogger(__name__)
_PAT_URL_RE = _re.compile(r"PAT_AUTHORIZATION_URL=(\S+)")


def _detect_dws_pat_authorization(exit_code: int, stdout: str, stderr: str) -> Optional[dict]:
    """Detect a dws PAT per-scope authorization interception and return a structured hint."""
    if not (m := _PAT_URL_RE.search(f"{stdout or ''}\n{stderr or ''}")):
        return None
    return {
        "authorization_url": m.group(1).rstrip(".,;"),
        "exit_code": exit_code,
        "reason": "dingtalk_pat_consent_required",
    }


def register_bash(
    toolkit: Toolkit, *, loader: Any, chat_id: Optional[str] = None,
    sandbox_session_id: Optional[str] = None, user_id: Optional[str] = None,
    scope: Any = None, source_run_id: Optional[str] = None,
) -> None:
    """Register the generic ``Bash`` tool and companion process-control tools."""
    if not _sandbox_enabled():
        return

    _sess = resolve_sandbox_session(sandbox_session_id, chat_id)
    from core.harness.registry.evaluation import is_evaluation_session

    _evaluation = is_evaluation_session(_sess)

    async def Bash(
        command: str, timeout: int | None = None, yield_time_ms: int = 60000, run_in_background: bool = False,
    ) -> ToolChunk:
        from core.config.local_mode import local_mode_enabled
        from core.files.edition import project_directory
        from core.harness.run_overrides import records_logs
        from core.llm.ports import command_execution
        from core.llm.runtime.workspace import mark_commands_ran
        from core.sandbox import (
            ProcessRequest as _ProcessRequest, SandboxError as _SandboxError,
            get_sandbox_provider as _get_provider,
        )
        from core.sandbox.permissions.dispatch_models import (
            LocalConfinementUnavailableError, PermissionEnforcementError, authorized_local_command,
        )
        from core.sandbox.workspace.resolution import workspace_directory
        from fastapi import HTTPException
        from .scoped_path import scoped_path

        scope_error, _ = await scoped_path(scope, user_id, session_id=_sess)
        if scope_error:
            return _resp_json(scope_error)
        cmd = (command or "").strip()
        if not cmd:
            return _resp_json({"error": "command 不能为空"})
        try:
            authorization = authorized_local_command(cmd)
        except PermissionEnforcementError as exc:
            return _resp_json({"error": str(exc), "exit_code": -1, "blocked": True})

        mark_commands_ran()
        provider = _get_provider()
        sandbox_launch = None
        if authorization is not None and provider.runs_on_host:
            try:
                sandbox_launch = await asyncio.to_thread(authorization.confine)
            except LocalConfinementUnavailableError as exc:
                return _resp_json({"error": str(exc), "exit_code": -1, "blocked": True, "sandbox_unavailable": True})
            logger.info(
                "[local-exec] preset=%s sandbox=%s",
                authorization.approval_mode,
                sandbox_launch.backend if sandbox_launch else "未启用（用户选择的权限档）",
            )

        if root := project_directory(scope):
            import shlex

            cmd = f"cd {shlex.quote(root)} && " + cmd
        if timeout is not None and timeout <= 0:
            return _resp_json({"error": "timeout 必须为正数；省略表示不设置命令执行期限。"})

        cap_run = getattr(loader, "capability_run", None)
        req = _ProcessRequest(
            script_content=cmd, script_name="_bash.sh",
            capability_run_id=getattr(cap_run, "run_id", None),
            capability_scope=getattr(cap_run, "scope_id", ""),
            language="bash", timeout=timeout, session_id=_sess, user_id=user_id,
            sandbox_launch=sandbox_launch,
            cwd=workspace_directory(_sess, scope=scope) if local_mode_enabled() and not _evaluation else None,
        )
        try:
            if not records_logs():
                result = await provider.run_to_completion(req)
                return await finish({**asdict(result), "status": "exited"})
            payload = await command_execution().start(
                provider, req, chat_id=chat_id, source_run_id=source_run_id,
                background=run_in_background, yield_time_ms=yield_time_ms,
            )
        except HTTPException as exc:
            return _resp_json({"error": exc.detail, "status": exc.status_code})
        except _SandboxError as exc:
            return _resp_json({"error": str(exc), "exit_code": -1})

        return _resp_json(payload) if payload.get("status") == "running" else await finish(payload)

    async def write_stdin(session_id: str, chars: str = "", yield_time_ms: int = 0) -> ToolChunk:
        from core.llm.ports import command_execution, command_records

        tid = await asyncio.to_thread(command_records().resolve_id, session_id, user_id, _sess)
        if chars not in ("", "\x03"):
            return _resp_json({"error": "stdin is closed; use empty input or Ctrl+C"})
        if chars:
            await command_execution().cancel(tid, user_id, _sess)
        else:
            await command_execution().wait(tid, user_id, _sess, max(0, min(yield_time_ms, 3000)))
        return await finish(await asyncio.to_thread(command_records().read, tid, user_id, _sess))

    async def background_process(session_id: str) -> ToolChunk:
        """Adopt an existing Bash process without executing the command again."""
        from core.llm.ports import command_execution
        from core.sandbox import get_sandbox_provider

        return _resp_json(await command_execution().adopt(
            get_sandbox_provider(), session_id, user_id=user_id, session_id=_sess, chat_id=chat_id, source_run_id=source_run_id,
        ))

    async def list_processes() -> ToolChunk:
        """List this user's command tasks in the current chat."""
        from core.llm.ports import command_records

        return _resp_json({"tasks": await asyncio.to_thread(command_records().list_owned, user_id, chat_id)})

    async def finish(payload: dict) -> ToolChunk:
        if pat := _detect_dws_pat_authorization(payload.get("exit_code"), payload.get("stdout", ""), payload.get("stderr", "")):
            payload["dingtalk_pat_authorization"] = pat
            payload["note"] = (
                "钉钉需要逐项授权（PAT）：把下面的授权链接原样发给用户，请其在钉钉中"
                "点击同意授权后，再重试刚才的 dws 命令。不要绕过授权或改用其它方式。\n"
                f"授权链接：{pat['authorization_url']}"
            )
        return _resp_json(payload)

    import core.sandbox.workspace.desktop as desktop_paths
    from core.files.edition import command_instructions
    from core.sandbox.workspace.paths import WORKSPACE
    from core.sandbox.workspace.resolution import path_rules

    rules = path_rules()
    instructions = (
        rules.bash_workspace_instructions(WORKSPACE, _sess, scope=scope)
        if rules is desktop_paths else rules.bash_workspace_instructions(WORKSPACE, _sess)
    )
    Bash.__doc__ = instructions + (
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
    ) + command_instructions(scope)
    write_stdin.__doc__ = (
        "按需读取 Bash 新增输出、短时等待或取消；不会重新执行命令。后台完成会自动通知，不要循环调用本工具或用 sleep 等待。\n\n"
        "Args:\n"
        "    session_id (`str`): Bash 返回的进程会话 ID，不是对话 ID。\n"
        "    chars (`str`): 空字符串表示等待；\\u0003 表示 Ctrl+C 中断。非 PTY 模式不接受其它输入。\n"
        "    yield_time_ms (`int`): 按需短读的等待毫秒数，默认 0，最多 3000。完成通知由后端负责，不要主动等待或循环读取。\n\n"
        "Returns:\n"
        "    JSON: {stdout, stderr, exit_code, execution_time_ms, status, session_id}；输出仅含新增内容。\n"
        "    running 表示继续运行；exited 时检查 exit_code 和 error。\n"
    )
    for fn in (background_process, list_processes, write_stdin, Bash):
        toolkit.append(function_tool(fn))
    logger.info("[factory] Registered Bash tool (chat_id=%s)", chat_id)

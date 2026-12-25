"""Grep tool — sandbox content search. Prefers ripgrep, falls back to grep -r when absent."""

from __future__ import annotations

import logging
import shlex
from functools import partial
from typing import Optional

from agentscope.tool import Toolkit, ToolResponse
from core.llm.factory.tools.definitions import function_tool
from core.projects.edition import ProjectScope

from ._common import (
    resolve_authorized_path,
    resolve_sandbox_session,
    resp_json,
    sandbox_exec_bash,
)

logger = logging.getLogger(__name__)

_OUTPUT_MODES = {"files_with_matches", "content", "count"}
DEFAULT_HEAD_LIMIT = 250
MAX_HEAD_LIMIT = 1000


def _build_grep_command(
    binary: str,
    *,
    pattern: str,
    path: str,
    glob: Optional[str],
    output_mode: str,
    case_insensitive: bool,
    line_numbers: bool,
    context_before: int,
    context_after: int,
    head: int,
) -> str:
    args = ["rg", "--no-heading"] if binary == "rg" else ["grep", "-rE"]
    if case_insensitive:
        args.append("-i")
    if glob:
        args += ["--glob" if binary == "rg" else "--include", shlex.quote(glob)]
    if output_mode == "files_with_matches":
        args.append("-l")
    elif output_mode == "count":
        args.append("-c")
    else:
        if line_numbers:
            args.append("-n")
        if context_before > 0:
            args += ["-B", str(int(context_before))]
        if context_after > 0:
            args += ["-A", str(int(context_after))]
    args += ["-e", shlex.quote(pattern), shlex.quote(path)]
    return " ".join(args) + f" 2>/dev/null | head -{head + 1}"


def register_grep(
    toolkit: Toolkit,
    *,
    chat_id: Optional[str] = None,
    sandbox_session_id: Optional[str] = None,
    user_id: Optional[str] = None,
    project_folder_name: Optional[str] = None,
    scope: Optional[ProjectScope] = None,
) -> None:
    _sess = resolve_sandbox_session(sandbox_session_id, chat_id)

    async def Grep(
        pattern: str,
        path: str = ".",
        glob: Optional[str] = None,
        output_mode: str = "files_with_matches",
        case_insensitive: bool = False,
        line_numbers: bool = True,
        context_before: int = 0,
        context_after: int = 0,
        head_limit: int = 0,
    ) -> "ToolResponse":  # type: ignore[name-defined]
        if not pattern or not isinstance(pattern, str):
            return resp_json({"error": "pattern 必须为非空字符串"})

        physical, err_resp = await resolve_authorized_path(
            path,
            project_folder_name=project_folder_name,
            scope=scope,
            user_id=user_id,
            session_id=_sess,
        )
        if err_resp is not None or physical is None:
            return err_resp

        if output_mode not in _OUTPUT_MODES:
            return resp_json(
                {
                    "error": (
                        f"不支持的 output_mode: {output_mode}。"
                        f"可选: {', '.join(sorted(_OUTPUT_MODES))}"
                    ),
                }
            )

        head = min(head_limit if head_limit > 0 else DEFAULT_HEAD_LIMIT, MAX_HEAD_LIMIT)
        search = partial(
            _build_grep_command,
            pattern=pattern,
            path=physical,
            glob=glob,
            output_mode=output_mode,
            case_insensitive=case_insensitive,
            line_numbers=line_numbers,
            context_before=context_before,
            context_after=context_after,
            head=head,
        )
        # One sandbox round trip: the first output line names the engine it picked.
        cmd = (
            f"if command -v rg >/dev/null 2>&1; then echo rg; {search('rg')}; "
            f"else echo grep; {search('grep')}; fi"
        )
        exit_code, stdout, stderr = await sandbox_exec_bash(
            cmd, chat_id=_sess, user_id=user_id, timeout=30
        )
        engine, _, stdout = stdout.partition("\n")
        binary = engine.strip() or "grep"
        if exit_code not in (0, 1):
            return resp_json({"error": f"搜索失败（{binary}）: {stderr or 'unknown'}"})

        raw_lines = [ln for ln in stdout.splitlines() if ln]
        truncated = len(raw_lines) > head
        raw_lines = raw_lines[:head]
        return resp_json(
            {
                "ok": True,
                "engine": binary,
                "pattern": pattern,
                "path": physical,
                "output_mode": output_mode,
                "matches": raw_lines,
                "num_matches": len(raw_lines),
                "truncated": truncated,
            }
        )

    Grep.__doc__ = (
        "按正则搜索文件内容。优先用 ripgrep，缺失则 fallback grep。\n\n"
        "直接搜索已挂载目录中的文本文件。二进制文档使用 Bash 调用文档工具处理。\n\n"
        "Args:\n"
        "    pattern (`str`): 正则表达式。\n"
        "    path (`str`): 搜索路径，默认 ``.``（本次会话的工作目录）；搜用户「我的空间」\n"
        "        时用 ``/myspace`` 或其子文件夹。\n"
        "    glob (`str`): 可选文件名 glob 过滤（如 ``*.py``）。\n"
        "    output_mode (`str`): files_with_matches | content | count。\n"
        "    case_insensitive (`bool`): -i。\n"
        "    line_numbers (`bool`): content 模式带行号（默认 true）。\n"
        "    context_before / context_after (`int`): content 模式上下文行数。\n"
        "    head_limit (`int`): 截断行数，0 = 默认 250，硬上限 1000。\n\n"
        "Returns:\n"
        "    JSON: ``{ok: true, engine, pattern, path, output_mode, matches: [...],\n"
        "             num_matches, truncated}``。\n"
    )

    toolkit.append(function_tool(Grep))
    logger.info("[factory] Registered Grep tool (chat_id=%s)", chat_id)

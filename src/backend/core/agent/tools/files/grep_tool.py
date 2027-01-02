"""Grep tool — sandbox content search. Prefers ripgrep, falls back to grep -r when absent."""

from __future__ import annotations

import logging
import shlex
from dataclasses import dataclass
from typing import Any, Optional

from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import function_tool
from core.agent.tools.results import ToolFailure, answered
from core.agent.tools.workspace_access import WorkspaceAccess

logger = logging.getLogger(__name__)

_OUTPUT_MODES = {"files_with_matches", "content", "count"}
DEFAULT_HEAD_LIMIT = 250
MAX_HEAD_LIMIT = 1000

_DESCRIPTION = (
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


@dataclass(frozen=True)
class GrepQuery:
    """What the model asked to search for; ``path`` is the model's, not the physical one."""

    pattern: str
    path: str
    glob: Optional[str] = None
    output_mode: str = "files_with_matches"
    case_insensitive: bool = False
    line_numbers: bool = True
    context_before: int = 0
    context_after: int = 0
    head_limit: int = 0

    @property
    def head(self) -> int:
        return min(self.head_limit if self.head_limit > 0 else DEFAULT_HEAD_LIMIT, MAX_HEAD_LIMIT)

    def command(self, binary: str, physical: str) -> str:
        args = ["rg", "--no-heading"] if binary == "rg" else ["grep", "-rE"]
        if self.case_insensitive:
            args.append("-i")
        if self.glob:
            args += ["--glob" if binary == "rg" else "--include", shlex.quote(self.glob)]
        if self.output_mode == "files_with_matches":
            args.append("-l")
        elif self.output_mode == "count":
            args.append("-c")
        else:
            if self.line_numbers:
                args.append("-n")
            if self.context_before > 0:
                args += ["-B", str(int(self.context_before))]
            if self.context_after > 0:
                args += ["-A", str(int(self.context_after))]
        args += ["-e", shlex.quote(self.pattern), shlex.quote(physical)]
        return " ".join(args) + f" 2>/dev/null | head -{self.head + 1}"


async def search_files(access: WorkspaceAccess, query: GrepQuery) -> dict[str, Any]:
    if not query.pattern or not isinstance(query.pattern, str):
        raise ToolFailure("pattern 必须为非空字符串")
    physical = await access.resolve(query.path)
    if query.output_mode not in _OUTPUT_MODES:
        options = ", ".join(sorted(_OUTPUT_MODES))
        raise ToolFailure(f"不支持的 output_mode: {query.output_mode}。可选: {options}")

    # One sandbox round trip: the first output line names the engine it picked.
    script = (
        f"if command -v rg >/dev/null 2>&1; then echo rg; {query.command('rg', physical)}; "
        f"else echo grep; {query.command('grep', physical)}; fi"
    )
    exit_code, stdout, stderr = await access.run_script(script, timeout=30)
    engine, _, stdout = stdout.partition("\n")
    binary = engine.strip() or "grep"
    if exit_code not in (0, 1):
        raise ToolFailure(f"搜索失败（{binary}）: {stderr or 'unknown'}")

    lines = [line for line in stdout.splitlines() if line]
    matches = lines[: query.head]
    return {
        "ok": True,
        "engine": binary,
        "pattern": query.pattern,
        "path": physical,
        "output_mode": query.output_mode,
        "matches": matches,
        "num_matches": len(matches),
        "truncated": len(lines) > query.head,
    }


def register_grep(toolkit: Toolkit, access: WorkspaceAccess) -> None:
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
    ) -> ToolChunk:
        query = GrepQuery(
            pattern=pattern,
            path=path,
            glob=glob,
            output_mode=output_mode,
            case_insensitive=case_insensitive,
            line_numbers=line_numbers,
            context_before=context_before,
            context_after=context_after,
            head_limit=head_limit,
        )
        return await answered(search_files(access, query))

    Grep.__doc__ = _DESCRIPTION
    toolkit.append(function_tool(Grep))
    logger.info("[factory] Registered Grep tool (chat_id=%s)", access.chat_id)

"""What the model is told when a confirmation does not end in the action."""

from __future__ import annotations

from core.workspace.sandbox.constants import (
    KIND_AUTOMATION,
    KIND_LOCAL_CMD,
    KIND_LOCAL_PATH_PREFIX,
    KIND_TOOL_PERMISSION,
    KIND_TOOL_PREFIX,
)


def non_interactive_error(kind: str) -> str:
    """Why a run without anyone to ask cannot do this."""
    if kind == KIND_LOCAL_CMD or kind.startswith(KIND_LOCAL_PATH_PREFIX):
        return "非交互模式（批量/子智能体）无法向用户确认本机操作，该操作已拒绝。请在主对话中由用户亲自执行或预先调整授权。"
    if kind == KIND_AUTOMATION or kind == KIND_TOOL_PERMISSION or kind.startswith(KIND_TOOL_PREFIX):
        return "非交互模式（批量/子智能体/渠道任务）无法向用户确认该工具操作，该操作已拒绝。请在可交互的主对话中由用户亲自执行。"
    return "非交互模式（批量/子智能体）禁止写用户「我的空间」。请改写到本次会话的工作目录（相对路径），或由用户在主对话中亲自操作。"


def intercept_message(kind: str, phase: str, op: str, logical_path: str, summary: str) -> str:
    """``phase``: ``dedup`` (a parallel call did it), ``deny`` or ``timeout``."""
    tgt = summary or logical_path
    if kind == KIND_AUTOMATION:
        return {
            "dedup": f"同一定时任务操作（{tgt}）的并发重复调用已由首个调用完成，本次自动跳过——这是正常去重，不是错误，无需重试。",
            "deny": f"用户拒绝了该定时任务操作（{tgt}）。不要重试该操作，请向用户说明已取消，或澄清其真实意图后再操作。",
            "timeout": f"等待用户确认该定时任务操作超时（{tgt}），已放弃未执行。请简短告知用户超时，让其重新发起。",
        }[phase]
    if kind == KIND_LOCAL_CMD or kind.startswith(KIND_LOCAL_PATH_PREFIX):
        return {
            "dedup": f"同一本机操作（{tgt}）的并发重复调用已由首个执行，本次自动跳过，无需重试。",
            "deny": f"用户拒绝了该本机操作（{tgt}）。不要重试，请向用户说明已取消，或澄清其真实意图后再操作。",
            "timeout": f"等待用户确认该本机操作超时（{tgt}），已放弃未执行。请简短告知用户超时。",
        }[phase]
    if kind == KIND_TOOL_PERMISSION or kind.startswith(KIND_TOOL_PREFIX):
        return {
            "dedup": f"同一工具操作（{tgt}）的并发重复调用已由首个执行，本次自动跳过，无需重试。",
            "deny": f"用户拒绝了该工具操作（{tgt}）。不要重试，请向用户说明已取消。",
            "timeout": f"等待用户确认该工具操作超时（{tgt}），已放弃未执行。请简短告知用户超时。",
        }[phase]
    return {
        "dedup": f"同一文件（{logical_path}）的并发重复{op}已由首个调用完成，本次自动跳过以避免重复产物——这是正常去重，不是错误，无需重试。",
        "deny": f"用户拒绝了对「我的空间」的{op}操作（{logical_path}）。不要重试该写入。如确需产物，改写到本次会话的工作目录（相对路径），或向用户澄清意图。",
        "timeout": f"等待用户确认对「我的空间」的{op}操作超时（{logical_path}），已放弃未写入。请简短告知用户超时，让其重新发起或改写到会话工作目录。",
    }[phase]

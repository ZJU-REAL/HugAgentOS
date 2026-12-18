"""Constants shared across the scheduled-task (automation) feature."""

from __future__ import annotations


# ── Vocabularies ────────────────────────────────────────────────────────────

# Scheduled-task tools whose calls leave a remote-effect receipt.
# Used by extension.py, remote_effect.py.
RECEIPT_TOOLS = frozenset({
    "create_scheduled_task", "update_scheduled_task", "delete_scheduled_task",
})

# Scheduled-task MCP tool name -> automation service action. Used by extension.py, tool_routing.py.
TOOLS = {
    "create_scheduled_task": "create_task", "list_scheduled_tasks": "list_tasks",
    "get_scheduled_task": "get_task", "update_scheduled_task": "update_task",
    "pause_scheduled_task": "pause_task", "resume_scheduled_task": "resume_task",
    "delete_scheduled_task": "delete_task",
}


# ── Limits and timeouts ─────────────────────────────────────────────────────

# Used by api/automations.py.
# ── 运行结果摘要截断策略（单一真源）────────────────────────────────────
# ScheduledTaskRun.result_summary 存的是**全文**：它同时是渠道（钉钉/飞书等）投递的正文，
# 在写库/执行侧截断会让定时消息只发出开头一段。所以截断一律发生在展示侧，且统一走
# truncate_summary，保证各处「被截断」的观感一致（都带省略号）。
SUMMARY_LIMIT_LIST = 500  # 运行历史列表：前端只做两行 line-clamp 展示

# Run-summary length for notification cards and the MCP brief.
# Used by extensions/mcp_servers/automation_task_mcp/impl.py, service.py, task_history.py.
SUMMARY_LIMIT_BRIEF = 200  # 通知中心卡片 / MCP brief：进模型上下文或小卡片，要更短

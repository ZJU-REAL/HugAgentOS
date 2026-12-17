"""Shared autonomous-loop constants.

Owner module for ``orchestration/loops``. Imports only the standard library.
"""

from __future__ import annotations

# ── 取值词表 ────────────────────────────────────────────────────────

# Reviewer verdicts routing the loop (reviewer emits them, driver acts on them).
DONE = "done"
CONTINUE = "continue"
OFF_TRACK = "off_track"
NEED_HUMAN = "need_human"

# Chat transcript label per terminal loop status (presentation, run).
LOOP_STATUS_ZH = {
    "completed": "✅ 已达成",
    "budget_exhausted": "⏳ 预算耗尽",
    "cancelled": "⛔ 已取消",
    "awaiting_human": "🙋 等待人工",
    "failed": "❌ 失败",
}

"""Shared IM channel constants: inbound limits, reset commands, API endpoints.

Owner module for ``integrations/channels``. Imports only the standard library;
mutable inbound state (locks, seen ids) stays in ``inbound_state``.
"""

from __future__ import annotations

# ── 取值词表 ────────────────────────────────────────────────────────

# Messages that start a fresh channel conversation (inbound_sessions).
RESET_COMMANDS = frozenset({
    "/new", "/clear", "/reset", "/restart",
    "新对话", "新会话", "清空", "清空上下文", "清除上下文",
    "重置", "重置对话", "重新开始",
})
# Slack message subtypes that carry user content (adapters/slack); others are skipped.
CONTENT_SUBTYPES = (None, "", "file_share", "thread_broadcast")


# ── 限制与超时 ───────────────────────────────────────────────────────

# Largest inbound attachment downloaded into a chat (inbound_attachments).
MAX_INBOUND_FILE_BYTES = 50 * 1024 * 1024
# Remembered message ids for duplicate delivery suppression (inbound_sessions).
SEEN_MAX = 4096
# How long a taken message is remembered across processes (inbound_sessions, relay_dispatch);
# platforms give up pushing it again within hours.
RECEIPT_DAYS = 7
# A message that arrives while the conversation still answers another one waits for its turn
# (inbound): how often it looks, and for how long at most.
BUSY_POLL_S = 2
BUSY_WAIT_S = 2 * 60 * 60
# Observed (non-addressed) group messages kept per chat and their text cap (inbound_observation, inbound_history).
OBSERVE_MAX = 60
OBSERVE_TEXT_MAX = 500
# Observed file index entries kept per chat (inbound_observation).
OBSERVE_FILE_INDEX_MAX = 100
# History backfill on first contact: look-back window (hours), message/char caps, timeout and
# consecutive-failure cutoff (inbound_history).
HISTORY_COLDSTART_WINDOW_H = 168
HISTORY_MAX_MESSAGES = 80
HISTORY_MAX_TOTAL_CHARS = 12000
HISTORY_TIMEOUT_S = 10
HISTORY_MAX_FAILURES = 3
# How long a desktop holds a claimed delivery without renewing it (relay, desktop_worker).
DELIVERY_LEASE_S = 45


# ── 路径与文件名 ─────────────────────────────────────────────────────

# DingTalk OpenAPI base URL (adapters/dingtalk*). Lark and Slack bases are env-configurable:
# settings.channels.lark_api_base / slack_api_base.
DINGTALK_API_BASE = "https://api.dingtalk.com"

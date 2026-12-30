"""Chat vocabulary and limits shared across modules.

Owner module for constants shared by ``core/chat`` and its consumers
(``core/agent_runtime``, ``api``, ``features/task_monitor``,
``features/correction``). Only the standard library may be imported here.

Mode slugs, metadata keys, model role keys, prompt kinds, evaluation verdicts
and reasons are persisted (chat_modes, message metadata, model role config,
prompt pool, message_feedback) and mirrored by the frontend; never change
their values.
"""
from __future__ import annotations

from typing import Dict

# ── 取值词表 ─────────────────────────────────────────────────────────────

# Built-in chat mode slugs (persisted as chat_modes.slug / sessions' mode_slug;
# chat/mode_types, modes, mode_policy, mode_router, mode_route_decision, mode_seed).
SLUG_STANDARD = "standard"
SLUG_TURBO = "turbo"
BUILTIN_SLUGS = (SLUG_STANDARD, SLUG_TURBO)

#: 「智能路由」虚拟模式：不落 chat_modes 表，每轮先识别意图再落到某个真实模式上。
#: 它是线上 ``mode_slug`` 的保留值，建模式时拒绝占用（chat/mode_policy, mode_router,
#: api/routes/v1/chat_modes）。
SLUG_AUTO = "auto"

# Slugs a user-created mode may not take (chat/modes).
RESERVED_SLUGS = (*BUILTIN_SLUGS, SLUG_AUTO)

# Model role key and prompt kind of the intent router
# (chat/mode_router, mode_route_decision, agent_runtime/intent_routing).
INTENT_ROUTER_ROLE_KEY = "intent_router"
INTENT_ROUTER_PROMPT_KIND = "intent_router"

# Intent-router result.source (chat/mode_router, mode_route_decision,
# agent_runtime/intent_routing).
ROUTE_SOURCE_LLM = "llm"
ROUTE_SOURCE_KEPT = "kept"
ROUTE_SOURCE_SINGLE = "single_candidate"
ROUTE_SOURCE_FIRST_TURN_STICKY = "first_turn_sticky"
ROUTE_SOURCE_FALLBACK = "fallback"

# Intent-router result.fallback_cause; the side-call causes (timeout,
# parse_error, tool_call, model_error) are CAUSE_* in core.llm.constants
# (chat/mode_router, mode_route_decision, agent_runtime/intent_routing).
CAUSE_DISABLED = "disabled"
CAUSE_NO_PERMISSION = "no_permission"
CAUSE_NO_CANDIDATES = "no_candidates"
CAUSE_INVALID_SLUG = "invalid_slug"
CAUSE_ROUTER_ERROR = "router_error"

#: 恢复 / steer / handoff 透传的上下文字段（chat/mode_router, agent_runtime/intent_routing）。
ROUTED_SLUG_KEY = "routed_mode_slug"
ROUTE_KEY = "intent_route"

# Message-metadata keys of the evaluation gate verdict and its "deciding" mark
# (chat/evaluation_gate, evaluation, runtime/completion, agent_runtime/evaluation_gating).
EVALUATION_GATE_STORAGE_KEY = "evaluation_gate"
#: 完成本轮时写在消息上的「判定中」标记：只有带它的回答才会出现在 ``gating`` 里。
EVALUATION_GATE_PENDING_KEY = "evaluation_gate_pending"

# Prompt kind and model role key of the evaluation gate
# (chat/evaluation_gate, agent_runtime/evaluation_gating).
EVALUATION_GATE_PROMPT_KIND = "evaluation_gate"
EVALUATION_GATE_ROLE_KEY = "evaluation_gate"

# Answer evaluation verdicts (message_feedback; chat/evaluation, evaluation_gate,
# features/task_monitor, features/correction).
ADOPT, REVISE, REJECT = "adopt", "revise", "reject"
VERDICTS: tuple[str, ...] = (ADOPT, REVISE, REJECT)
NEGATIVE_VERDICTS = (REVISE, REJECT)  # raise a correction ticket; features/correction, features/inspection
VERDICT_LABELS: Dict[str, str] = {ADOPT: "满意", REVISE: "需修改", REJECT: "不满意"}

# Preset reasons offered for revise / reject, in display order. ``accuracy`` and ``efficiency``
# keep their keys from the first version (same meaning), so earlier records still read right.
EVALUATION_REASONS: Dict[str, str] = {
    "accuracy": "模型回答不准确",
    "source": "数据获取来源不准确",
    "calculation": "数据统计计算错误",
    "definition": "数据口径出错",
    "intent": "模型误解用户意图",
    "efficiency": "模型回答效率低",
}
# Retired reasons: no longer offered, but records that carry them still display.
EVALUATION_LEGACY_REASONS: Dict[str, str] = {
    "completeness": "完整性",
    "actionability": "可操作性",
}
# Labels of every reason a record may carry (chat/evaluation,
# features/correction, features/task_monitor).
EVALUATION_REASON_LABELS: Dict[str, str] = {**EVALUATION_REASONS, **EVALUATION_LEGACY_REASONS}

# Derived states for answers nobody rated (chat/evaluation, features/task_monitor/quality).
EVALUATION_DEFAULT_ADOPT = "default_adopt"  # simple task, reminder window passed
EVALUATION_SPOT_CHECK = "spot_check"        # complex task, reminder window passed
EVALUATION_PENDING = "pending"              # still inside the reminder window
EVALUATION_NOT_NEEDED = "not_needed"        # the evaluation gate judged it not worth rating (switch on only)

# Message-metadata key marking an assistant message still being written
# (chat/inflight, chat/runtime/snapshots).
IN_FLIGHT_KEY = "in_flight"

# Slash commands that initialise project instructions (chat/project_init, chat/context).
INIT_COMMANDS = frozenset({"/init", "/初始化指令"})

# Tools whose "running" card should appear immediately even when the first
# streaming chunk still has empty args. Needed for tools whose args take the
# LLM a noticeable amount of time to finish writing (e.g. long JSON params),
# otherwise the UI shows only the generic typing placeholder until the tool
# result finally arrives (chat/tool_payloads, agent_runtime streams).
FAST_EMIT_TOOLS = frozenset(
    {
        "Bash",
        "write_stdin",
        "Read",
        "Edit",
        "Write",
        "Glob",
        "Grep",
    }
)

# ── 限制与超时 ───────────────────────────────────────────────────────────

# Longest stored message content; chat_messages.content has a CHECK
# constraint of this many characters (chat/limits, chat/schemas,
# chat/operations/schemas).
MESSAGE_CONTENT_MAX = 100_000

# Most reminders sent for one unrated answer (chat/evaluation,
# api/routes/v1/chats/evaluations).
EVALUATION_REMINDER_LIMIT = 5

# Longest evaluation comment (chat/evaluation, api/routes/v1/chats/feedback).
EVALUATION_COMMENT_MAX = 2000

# Longest audio clip accepted for transcription, and its byte bound for
# 16 kHz 16-bit mono plus header (chat/audio_transcription, api/routes/v1/audio).
AUDIO_MAX_SECONDS = 120
AUDIO_MAX_BYTES = 16000 * 2 * AUDIO_MAX_SECONDS + 4096

"""Harness vocabulary, logging switches and limits shared across modules.

Owner module for constants shared by ``core/harness`` and its consumers
(``core/llm``, ``core/chat``, ``core/agent_runtime``, ``features/desktop``,
``features/task_monitor``). Only the standard library may be imported here.

Usage sources are written into usage-ledger metadata, header names are a wire
contract between the gateway client and route, and environment variable names
are deployment settings; none of their values may change.

Logging switches are read through the module (``harness_constants.X``) so
tests can monkeypatch them.
"""
from __future__ import annotations

import os

# ── 取值词表 ─────────────────────────────────────────────────────────────

# ``metadata["source"]`` of model calls made beside a turn rather than as its own
# work. Their tokens are real spend, but they are not the task's model calls or
# retries. Producers: chat/followups, agent_runtime/intent_routing,
# agent_runtime/evaluation_gating; readers: llm/runtime/streaming,
# features/task_monitor.
SOURCE_FOLLOWUP = "followup"
SOURCE_INTENT_ROUTER = "intent_router"
SOURCE_EVALUATION_GATE = "evaluation_gate"
SIDE_CALL_SOURCES = frozenset({SOURCE_FOLLOWUP, SOURCE_INTENT_ROUTER, SOURCE_EVALUATION_GATE})

# Wire contract shared by the uploading client and the receiving gateway route
# (harness/registry/transfer_channels, llm/tools/cloud_gateway,
# features/desktop/api/capability_tools).
UPLOAD_OPTIONS_HEADER = "x-capability-upload-options"
UPLOAD_SCHEMA_HEADER = "x-capability-schema"

# Audit action of each sandbox tool; the keys are also the tool names whose
# calls get a sandbox audit record (audit_logs.action is persisted;
# harness/log_audit, harness/log_writer).
SANDBOX_AUDIT_ACTIONS = {
    "Bash": "sandbox.bash.exec",
    "sandbox_put_artifact": "sandbox.artifact.put",
    "sandbox_get_artifact": "sandbox.artifact.get",
    "Write": "sandbox.file.write",
    "Edit": "sandbox.file.edit",
    "Read": "sandbox.file.read",
    "Grep": "sandbox.file.grep",
    "Glob": "sandbox.file.glob",
}

# ── 限制与超时 ───────────────────────────────────────────────────────────

# Longest upload-options header the gateway route accepts
# (features/desktop/api/capability_tools).
MAX_UPLOAD_OPTIONS_CHARS = 16000

# Call-log switches (harness/log_writer, log_records).
TOOL_LOG_ENABLED = os.getenv("TOOL_CALL_LOG_ENABLED", "true").lower() == "true"
SUBAGENT_LOG_ENABLED = os.getenv("SUBAGENT_LOG_ENABLED", "true").lower() == "true"
SKILL_LOG_ENABLED = os.getenv("SKILL_LOG_ENABLED", "true").lower() == "true"
SANDBOX_AUDIT_ENABLED = os.getenv("SANDBOX_AUDIT_ENABLED", "true").lower() == "true"

# Size caps of logged results and script output (harness/log_records).
MAX_RESULT_BYTES = int(os.getenv("LOG_MAX_RESULT_BYTES", 64 * 1024))
MAX_STDOUT_BYTES = int(os.getenv("LOG_MAX_STDOUT_BYTES", 64 * 1024))

# Field-name patterns masked in logged arguments (harness/log_context,
# log_records).
REDACT_FIELDS = [
    s.strip()
    for s in os.getenv(
        "LOG_REDACT_FIELDS",
        "password,token,api_key,apikey,authorization,secret,access_key",
    ).split(",")
    if s.strip()
]

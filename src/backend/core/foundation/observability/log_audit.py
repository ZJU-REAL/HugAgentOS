"""Write sandbox tool calls as security audit events."""

from __future__ import annotations

from typing import Any, Dict, Optional

from core.foundation.db.engine import SessionLocal
from core.foundation.db.repository import AuditLogRepository
from core.foundation.harness.constants import SANDBOX_AUDIT_ACTIONS
from core.foundation.infra.logging import get_logger
from core.foundation.infra.time import utc_now
from core.foundation.observability import log_context
from sqlalchemy.orm import Session

logger = get_logger(__name__)

# Any other call status is audited as "failure".
_AUDIT_STATUS = {"success": "success", "error": "error"}


async def resolve_sandbox_id(session_id: Optional[str]) -> Optional[str]:
    """Look up the current sandbox instance id from the sandbox provider by session key (default = chat_id). Pure query; None on failure."""
    if not session_id:
        return None
    try:
        from core.workspace.sandbox import get_sandbox_provider

        return await get_sandbox_provider().current_sandbox_id(session_id)
    except (
        Exception
    ):  # noqa: BLE001 — audit enrichment is best-effort, must never affect the main path
        return None


def insert_sandbox_audit(record: Dict[str, Any], *, action: str, details: Dict[str, Any]) -> None:
    """Write one resource=sandbox security audit row. Best-effort: failure only degrades to a log entry, never affects the main path."""
    sandbox_id = record["sandbox_id"]
    db: Session = SessionLocal()
    try:
        # Reuse the audit repository's write (has its own add/commit/rollback; audit failure doesn't block the main path).
        AuditLogRepository(db).create(
            {
                "user_id": record.get("user_id")
                or None,  # empty string would trip the FK constraint; normalize to NULL
                "action": action,
                "resource_type": "sandbox",
                "resource_id": str(sandbox_id)[:64],
                "sandbox_id": str(sandbox_id)[:128],
                "details": details,
                "trace_id": record.get("trace_id"),
                "status": _AUDIT_STATUS.get(record.get("status") or "success", "failure"),
                "created_at": record.get("created_at") or utc_now(),
            }
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("sandbox_audit_write_failed", error=str(exc), sandbox=str(sandbox_id))
    finally:
        db.close()


def write_sandbox_audit_sync(record: Dict[str, Any]) -> None:
    """Write one sandbox-type tool call as a security audit event (resource=sandbox / sandbox instance id).

    Separate from tool-call logging: audits let "Security Management → Audit
    Logs" distinguish and filter by sandbox instance. details only summarizes
    the input args (redacted + truncated), never dumps full results.
    """
    if not record.get("sandbox_id"):
        return
    tool_name = record.get("tool_name")
    action = SANDBOX_AUDIT_ACTIONS.get(tool_name, "sandbox.tool.call")
    args_safe = log_context.sanitize_tool_args(record.get("tool_args"))
    details: Dict[str, Any] = {"tool": tool_name}
    if isinstance(args_safe, dict):
        cmd = args_safe.get("command")
        if cmd is not None:
            preview, _ = log_context.truncate_log_text(str(cmd), 2000)
            details["command"] = preview
        # File/search tools: record path and pattern (not large fields like content) to trace what was changed/read.
        for k in ("file_path", "filename", "path", "pattern", "artifact_id", "name"):
            if args_safe.get(k) is not None:
                details[k] = args_safe[k]
    if record.get("error_message"):
        details["error"], _ = log_context.truncate_log_text(str(record["error_message"]), 500)

    insert_sandbox_audit(record, action=action, details=details)


def write_skill_sandbox_audit_sync(record: Dict[str, Any]) -> None:
    """Skill script execution (run_script) = running code in the sandbox; write one sandbox.skill.run audit.

    Triggered only by run_script (view / auto_load do not execute code in the
    sandbox); skipped when there is no sandbox instance.
    """
    if not record.get("sandbox_id"):
        return
    details: Dict[str, Any] = {
        "skill_id": record.get("skill_id"),
        "skill_name": record.get("skill_name"),
        "script_name": record.get("script_name"),
        "script_language": record.get("script_language"),
    }
    if record.get("error_message"):
        details["error"], _ = log_context.truncate_log_text(str(record["error_message"]), 500)

    insert_sandbox_audit(record, action="sandbox.skill.run", details=details)

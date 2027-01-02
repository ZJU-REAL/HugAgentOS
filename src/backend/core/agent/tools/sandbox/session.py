"""The sandbox session a run's tools share, and short scripts run in it."""

from __future__ import annotations

from typing import Optional

from core.workspace import sandbox
from core.workspace.sandbox import ProcessRequest, SandboxError


def resolve_sandbox_session(
    sandbox_session_id: Optional[str], chat_id: Optional[str]
) -> Optional[str]:
    return sandbox_session_id or chat_id


async def sandbox_exec_bash(
    script: str, *, chat_id: Optional[str], user_id: Optional[str] = None, timeout: int = 30
) -> tuple[int, str, str]:
    """Run a bash script in the sandbox and return ``(exit_code, stdout, stderr)``."""
    try:
        result = await sandbox.get_sandbox_provider().run_to_completion(
            ProcessRequest(
                script_content=script,
                script_name="_tool_helper.sh",
                language="bash",
                timeout=max(1, min(int(timeout or 30), 60)),
                session_id=chat_id,
                user_id=user_id,
            )
        )
        return result.exit_code, result.stdout, result.stderr
    except SandboxError as exc:
        return -1, "", str(exc)

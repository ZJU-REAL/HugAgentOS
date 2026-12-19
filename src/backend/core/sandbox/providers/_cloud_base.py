"""Shared cloud-sandbox process-stdin helper mixin."""

from __future__ import annotations

from typing import Optional

from core.sandbox.processes.completion import CompletionMixin


class CloudSandboxMixin(CompletionMixin):
    """Shared ``write_stdin`` implementation for cloud sandbox providers."""

    async def write_stdin(
        self,
        session_id: str,
        *,
        sandbox_session_id: str,
        user_id: Optional[str] = None,
        chars: str = "",
        yield_time_ms: int = 60000,
    ) -> dict:
        from core.sandbox.processes.cloud import process_service

        return await process_service(self).write(
            session_id,
            sandbox_session_id=sandbox_session_id,
            user_id=user_id,
            chars=chars,
            yield_time_ms=yield_time_ms,
        )

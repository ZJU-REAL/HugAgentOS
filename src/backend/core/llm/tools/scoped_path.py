"""A file tool's project check and target path, without database reads on the event loop."""

from __future__ import annotations

import asyncio
from typing import Optional

from core.sandbox.workspace.resolution import to_physical_path


def _resolve(scope, user_id, path, session_id, write):
    from .project_source_access import current_scope_error

    error = current_scope_error(scope, user_id, write=write)
    if error or path is None:
        return error, None
    return None, to_physical_path(path, user_id, session_id=session_id, scope=scope)


async def scoped_path(
    scope, user_id: Optional[str], path: Optional[str] = None, *,
    session_id: Optional[str] = None, write: bool = False,
) -> tuple[Optional[dict], Optional[str]]:
    """``(error, None)`` when the project scope refuses the call, else ``(None, physical path)``.

    Without a project scope both answers are pure. With one, the scope verdict
    may need the database (a call without a permission ticket) and so may the
    path (a team project's folder), so both are resolved in one worker thread.
    ``path`` None checks the scope only.
    """
    if not scope:
        return None, None if path is None else to_physical_path(path, user_id, session_id=session_id)
    return await asyncio.to_thread(_resolve, scope, user_id, path, session_id, write)

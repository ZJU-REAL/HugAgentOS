"""Shared helpers for the file-operation tools."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import os
import shlex
from typing import Any, Optional

from agentscope.message import Base64Source, DataBlock
from agentscope.tool._response import ToolChunk
from core.llm.tools._tool_helpers import resp_json
from core.projects.edition import ProjectScope

logger = logging.getLogger(__name__)


async def resp_image(
    image_bytes: bytes, mime_type: str, *, name: str, meta: Optional[dict[str, Any]] = None,
) -> ToolChunk:
    """Return image bytes inline as a DataBlock alongside a JSON metadata block."""
    payload: dict[str, Any] = {"type": "image", "mime_type": mime_type, "size": len(image_bytes), **(meta or {})}
    data = await asyncio.to_thread(lambda: base64.b64encode(image_bytes).decode("ascii"))
    return ToolChunk(content=[
        *resp_json(payload).content,
        DataBlock(type="data", source=Base64Source(type="base64", media_type=mime_type, data=data), name=name),
    ])


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


def _write_bytes(path: str, data: bytes) -> None:
    if parent := os.path.dirname(path):
        os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


async def read_local_bytes(path: str) -> bytes:
    return await asyncio.to_thread(_read_bytes, path)


async def write_local_bytes(path: str, data: bytes) -> None:
    await asyncio.to_thread(_write_bytes, path, data)


def response_metadata(response: ToolChunk, metadata: dict[str, Any]) -> ToolChunk:
    """Merge metadata into the leading JSON text block, preserving image blocks."""
    block = response.content[0]
    block.text = json.dumps({**json.loads(block.text), **metadata}, ensure_ascii=False)
    return response


def resolve_sandbox_session(sandbox_session_id: Optional[str], chat_id: Optional[str]) -> Optional[str]:
    return sandbox_session_id or chat_id


async def sandbox_exec_bash(
    script: str, *, chat_id: Optional[str], user_id: Optional[str] = None, timeout: int = 30,
) -> tuple[int, str, str]:
    """Run a bash script in the sandbox and return ``(exit_code, stdout, stderr)``."""
    from core.sandbox import ProcessRequest, SandboxConnectError, SandboxError, get_sandbox_provider

    try:
        result = await get_sandbox_provider().run_to_completion(
            ProcessRequest(
                script_content=script, script_name="_tool_helper.sh", language="bash",
                timeout=max(1, min(int(timeout or 30), 60)), session_id=chat_id, user_id=user_id,
            )
        )
        return result.exit_code, result.stdout, result.stderr
    except (SandboxError, SandboxConnectError) as exc:
        return -1, "", str(exc)


def shell_quote(value: str) -> str:
    return shlex.quote(value)


def register_file_artifact(
    *, user_id: str, chat_id: Optional[str], filename: str, content: bytes, scope: Optional[ProjectScope] = None,
) -> Optional[dict[str, Any]]:
    """Create an immutable downloadable snapshot of a sandbox file."""
    from core.files.artifacts.generated import store_generated_files as _store_generated_files

    if not user_id or not filename:
        return None
    name = filename.rsplit("/", 1)[-1]
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    refs = _store_generated_files(
        [{"name": name, "size": len(content), "content_b64": base64.b64encode(content).decode("ascii"), "mime_type": mime}],
        user_id=user_id, source="sandbox", extra_metadata={"chat_id": chat_id} if chat_id else None,
    )
    return dict(refs[0]) if refs else None


def pin_artifact_to_workspace(ref: dict[str, Any]) -> bool:
    """Pin an artifact ref into the per-run workspace state."""
    file_id = ref.get("file_id") if isinstance(ref, dict) else None
    if not file_id:
        return False
    try:
        from core.llm.runtime import workspace as _workspace

        if pinned := _workspace.pin(
            file_id=str(file_id), name=ref.get("name"), mime_type=ref.get("mime_type"),
            size=ref.get("size"), url=ref.get("url"),
        ):
            _workspace.mark_active()
        return pinned
    except Exception as exc:  # noqa: BLE001
        logger.warning("[artifact-sync] pin_to_workspace failed for %s: %s", file_id, exc)
        return False


def make_unified_diff(path: str, old_content: str, new_content: str, n_context: int = 3) -> str:
    import difflib

    return "\n".join(difflib.unified_diff(
        old_content.splitlines(keepends=False), new_content.splitlines(keepends=False),
        fromfile=f"a/{path}", tofile=f"b/{path}", n=n_context, lineterm="",
    ))


async def resolve_authorized_path(
    file_path: str, *, project_folder_name: Optional[str], scope: Optional[ProjectScope],
    user_id: Optional[str], session_id: Optional[str], write: bool = False,
) -> tuple[Optional[str], Optional[ToolChunk]]:
    """Validate workspace/project path & scope access and translate to physical path."""
    from core.sandbox.workspace.resolution import validate_project_scope_path, validate_workspace_path

    from .scoped_path import scoped_path

    path_error = validate_workspace_path(file_path) or validate_project_scope_path(file_path, project_folder_name)
    scope_error, physical = await scoped_path(
        scope, user_id, None if path_error else file_path, session_id=session_id, write=write
    )
    if scope_error:
        return None, resp_json(scope_error)
    if path_error:
        return None, resp_json({"error": path_error})
    return physical, None


async def read_sandbox_or_local_file(
    provider: Any, session_id: Optional[str], physical: str, *, user_id: Optional[str], is_local: bool,
) -> bytes:
    from core.sandbox.permissions.dispatch_models import require_local_path_permission

    if is_local:
        require_local_path_permission(physical, "read")
        return await read_local_bytes(physical)
    return await provider.get_file(session_id, physical, user_id=user_id)


async def write_sandbox_or_local_file(
    provider: Any, session_id: Optional[str], physical: str, data: bytes,
    *, user_id: Optional[str], is_local: bool, caller_tag: str,
) -> Optional[ToolChunk]:
    """Snapshot (best-effort in local mode) and write bytes, returning an error response on failure."""
    from core.sandbox import SandboxConnectError, SandboxError
    from core.sandbox.permissions.dispatch_models import PermissionEnforcementError, require_local_path_permission

    try:
        from core.harness.registry.local_files import maybe_snapshot_local

        maybe_snapshot_local(physical)
    except Exception as fallback_error:
        from core.infra.failures import record_best_effort_failure

        record_best_effort_failure(caller_tag, fallback_error)
    try:
        if is_local:
            require_local_path_permission(physical, "write")
            await write_local_bytes(physical, data)
        else:
            await provider.put_file(session_id, physical, data, user_id=user_id)
    except PermissionEnforcementError as exc:
        return resp_json({"error": str(exc), "blocked": True})
    except (SandboxError, SandboxConnectError, OSError) as exc:
        return resp_json({"error": f"写入失败: {exc}"})
    return None

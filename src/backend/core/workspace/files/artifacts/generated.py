"""Persist generated artifacts and resolve authorized artifact inputs."""

import base64
import logging
from pathlib import Path
from typing import Any, Optional

from core.foundation.config.settings import settings
from core.foundation.db import engine as db_engine
from core.foundation.db.repository import ArtifactRepository
from core.foundation.infra.failures import record_best_effort_failure
from core.workspace.files import storage as object_storage
from core.workspace.files.artifact_bytes import download_artifact_bytes
from core.workspace.files.artifacts import lookup, store
from core.workspace.files.artifacts.local_reference import is_local_file_ref
from core.workspace.files.artifacts.refs import stored_artifact_key

logger = logging.getLogger(__name__)
MAX_ARTIFACT_FILE_SIZE = settings.sandbox.artifact_max_bytes


def store_generated_file_path(
    file_path: str | Path,
    *,
    name: str,
    mime_type: str,
    user_id: Optional[str],
    source: str,
    extra_metadata: Optional[dict[str, Any]] = None,
) -> dict[str, Any] | None:
    """Persist a generated file from disk and return a normalized artifact ref."""
    metadata: dict[str, Any] = {"source": source}
    if user_id:
        metadata["user_id"] = user_id
    try:
        item = store.save_artifact_file(
            file_path=file_path,
            name=name,
            mime_type=mime_type,
            extension=Path(name).suffix.lstrip("."),
            metadata={**metadata, **(extra_metadata or {})},
        )
    except Exception as exc:
        logger.warning("failed to persist generated artifact %s: %s", name, exc)
        return None
    return {
        "file_id": item["file_id"],
        "name": item["name"],
        "url": f"/files/{item['file_id']}",
        "mime_type": item["mime_type"],
        "size": item["size"],
        "storage_key": item["storage_key"],
    }


class _Refused(Exception):
    """An input that cannot be used; the message is what the model reads."""


def _registry_failed(error: Exception) -> None:
    record_best_effort_failure("core.agent.tools._tool_helpers:_resolve_artifact_files", error)


def _authorized_key(artifact_id: str, user_id: str | None) -> str:
    """Where the file is stored: by its row, else by its record in the registry."""
    denied = _Refused(f"无权访问 artifact '{artifact_id}'")
    key, foreign = None, False
    try:
        with db_engine.SessionLocal() as db:
            row = ArtifactRepository(db).get_by_id(artifact_id)
            foreign = row is not None and bool(user_id) and row.user_id != user_id
            if row is not None and not foreign:
                key = stored_artifact_key(row.artifact_id, row.storage_key)
    except Exception as error:
        _registry_failed(error)
    if foreign:
        raise denied
    if key:
        return key
    try:
        item = lookup.get_artifact(artifact_id) or {}
    except Exception as error:
        item = {}
        _registry_failed(error)
    owner = (item.get("metadata") or {}).get("user_id")
    if user_id and owner and owner != user_id:
        raise denied
    if not item.get("storage_key"):
        raise _Refused(f"artifact '{artifact_id}' 不存在或已删除")
    return item["storage_key"]


def _input_bytes(filename: str, artifact_id: str, user_id: str | None) -> bytes:
    if is_local_file_ref(artifact_id):
        content = download_artifact_bytes(artifact_id, filename, "artifact input", user_id=user_id)
        if content is None:
            raise _Refused(f"artifact '{artifact_id}' 不存在或无权访问")
        if len(content) > MAX_ARTIFACT_FILE_SIZE:
            raise _Refused(f"artifact 文件 '{filename}' 过大")
        return content
    key, storage = _authorized_key(artifact_id, user_id), object_storage.get_storage()
    try:
        content = storage.download_bytes(key)
    except Exception as exc:
        raise _Refused(f"artifact 文件 '{filename}' 读取失败: {exc}") from exc
    if len(content) > MAX_ARTIFACT_FILE_SIZE:
        raise _Refused(
            f"artifact 文件 '{filename}' 过大: "
            f"{len(content)} bytes > {MAX_ARTIFACT_FILE_SIZE} bytes"
        )
    return content


def resolve_artifact_files(
    artifact_refs: dict[str, str],
    user_id: str | None,
) -> tuple[dict[str, str] | None, str | None]:
    """Resolve artifact:<id> references to base64-encoded binary content.

    Returns (files_b64_dict, error_message).
    """
    result: dict[str, str] = {}
    try:
        for filename, artifact_id in (artifact_refs or {}).items():
            content = _input_bytes(filename, artifact_id, user_id)
            result[filename] = base64.b64encode(content).decode("ascii")
    except _Refused as refused:
        return None, str(refused)
    return result or None, None

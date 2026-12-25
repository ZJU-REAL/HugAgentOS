"""Shared helpers for reading artifact contents and classifying them by source.

All functions are defensive: they return empty/None on failure so callers
(hooks, tools) can degrade gracefully without wrapping every call in try/except.
"""

from __future__ import annotations
from core.infra.time import utc_now

import logging
from typing import Any, Dict, Optional, Tuple
from sqlalchemy import func
from core.files.constants import SOURCE_AI_GENERATED, SOURCE_USER_UPLOAD

logger = logging.getLogger(__name__)


# Variants treated as ai_generated (set by different tool pipelines).
_AI_SOURCES = {SOURCE_AI_GENERATED, "code_exec_direct", "skill_script", "code_exec"}


def infer_source(art) -> str:
    """Classify an Artifact row as user_upload vs ai_generated.

    Checks extra_data["source"] first; falls back to the artifact_id prefix
    convention (rows created before the source field was introduced).
    """
    extra = art.extra_data or {}
    src = (extra.get("source") or "").strip()
    if src == SOURCE_USER_UPLOAD:
        return SOURCE_USER_UPLOAD
    if src in _AI_SOURCES:
        return SOURCE_AI_GENERATED
    if (art.artifact_id or "").startswith("ua_"):
        return SOURCE_USER_UPLOAD
    return SOURCE_AI_GENERATED


def resolve_artifact_storage(
    file_id: str,
    fallback_filename: str = "file",
) -> Tuple[Optional[str], str]:
    """Resolve (storage_key, filename) by file_id.

    The database row decides, because edits and moves rewrite its key; the artifact
    registry answers for files without a row and for rows holding a placeholder key.
    Returns (None, fallback_filename) if neither finds a match.
    """
    row_key: Optional[str] = None
    filename = fallback_filename
    try:
        from core.db.engine import SessionLocal
        from core.db.models import Artifact as ArtifactModel
        with SessionLocal() as db:
            row = db.query(ArtifactModel.storage_key, ArtifactModel.filename).filter(
                ArtifactModel.artifact_id == file_id
            ).first()
        if row is not None and row.storage_key:
            row_key, filename = row.storage_key, row.filename or filename
    except Exception as e:
        logger.warning(f"Artifact lookup: DB query failed for {file_id}: {e}")
    if row_key and row_key != f"artifacts/{file_id}":
        return row_key, filename

    try:
        from core.files.artifacts.store import get_artifact
        item = get_artifact(file_id)
        if item and item.get("storage_key"):
            return item["storage_key"], item.get("name") or filename
    except Exception as fallback_error:
        from core.infra.failures import record_best_effort_failure
        record_best_effort_failure('core.files.artifacts.reader:resolve_artifact_storage', fallback_error)
    return row_key, filename


def fetch_parsed_text(
    file_id: str,
    user_id: Optional[str] = None,
    *,
    prefetched_bytes: Optional[bytes] = None,
) -> str:
    """Return the artifact's parsed text, populating Artifact.parsed_text on miss.

    Returns "" on any failure (missing, deleted, unauthorized, parse error). Parse errors
    are persisted to Artifact.parse_error to avoid retry churn. ``prefetched_bytes`` saves
    callers that already downloaded the file (read_artifact's sheet/slide probes) a second
    storage round-trip.
    """
    if not file_id:
        return ""

    from core.files.artifacts.local_reference import authorized_reference, is_local_file_ref
    if is_local_file_ref(file_id):
        item = authorized_reference(file_id, user_id)
        if not item:
            return ""
        try:
            from pathlib import Path
            from core.files.content.file_parser import parse_file
            # Live files must never use the immutable-artifact parsed-text cache.
            return parse_file(Path(item["path"]).read_bytes(), item["name"]) or ""
        except (OSError, RuntimeError, ValueError):
            return ""

    try:
        from core.db.engine import SessionLocal
        from core.db.models import Artifact as ArtifactModel
    except Exception as e:
        logger.warning(f"artifact_reader: DB imports failed: {e}")
        return ""

    with SessionLocal() as db:
        art = db.query(
            ArtifactModel.user_id, ArtifactModel.deleted_at, ArtifactModel.parsed_text,
            ArtifactModel.storage_key, ArtifactModel.filename,
        ).filter(ArtifactModel.artifact_id == file_id).first()
    if art is None or art.deleted_at is not None:
        return ""
    if user_id and art.user_id != user_id:
        logger.warning(
            f"artifact_reader: user {user_id} denied access to {file_id} (owner={art.user_id})"
        )
        return ""
    if art.parsed_text:
        return art.parsed_text

    # Downloading and parsing may take minutes; no connection is held meanwhile.
    filename = art.filename or "file"
    parsed, error = "", None
    try:
        from core.files.content.file_parser import parse_file
        from core.infra.exceptions import StorageError
        from core.files.storage import get_storage

        file_bytes = (
            prefetched_bytes
            if prefetched_bytes is not None
            else get_storage().download_bytes(art.storage_key)
        )
        parsed = parse_file(file_bytes, filename) or ""
    except (StorageError, RuntimeError) as e:
        error = f"{type(e).__name__}: {e}"
        logger.warning(f"artifact_reader: parse failed for {filename} ({file_id}): {error}")
    except Exception as e:
        logger.warning(
            f"artifact_reader: unexpected parse error for {filename} ({file_id}): {e}"
        )
    if parsed or error:
        _save_parse_result(file_id, art.storage_key, parsed, error)
    return parsed


def _save_parse_result(file_id: str, storage_key: str, parsed: str, error: Optional[str]) -> None:
    """Record a parse on the row, unless the file was replaced or deleted meanwhile."""
    from core.db.engine import SessionLocal
    from core.db.models import Artifact as ArtifactModel
    from core.files.artifacts.summary import build_summary_from_text

    with SessionLocal() as db:
        art = db.query(ArtifactModel).filter(
            ArtifactModel.artifact_id == file_id,
            ArtifactModel.storage_key == storage_key,
            ArtifactModel.deleted_at.is_(None),
        ).first()
        if art is None:
            return
        if error is not None:
            art.parse_error = error[:500]
        else:
            art.parsed_text = parsed
            art.parsed_at = utc_now()
            art.parse_error = None
            if not art.summary:
                try:
                    art.summary = build_summary_from_text(
                        parsed, art.filename or "file", art.mime_type or "",
                    )
                except Exception as e:
                    logger.debug(
                        "artifact_reader: summary derivation failed for %s: %s", file_id, e
                    )
        db.commit()


def load_artifact_meta(file_id: str, user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Return lightweight artifact metadata (no parsed_text), or None if inaccessible."""
    if not file_id:
        return None
    from core.files.artifacts.local_reference import authorized_reference, is_local_file_ref
    if is_local_file_ref(file_id):
        item = authorized_reference(file_id, user_id)
        if not item:
            return None
        return {"file_id": file_id, "filename": item["name"], "name": item["name"],
                "mime_type": item["mime_type"], "size_bytes": item["size"], "summary": "",
                "source": SOURCE_AI_GENERATED, "parse_error": None, "has_parsed_text": False}

    try:
        from core.db.engine import SessionLocal
        from core.db.models import Artifact as ArtifactModel
    except Exception as e:
        logger.warning(f"artifact_reader: DB imports failed: {e}")
        return None

    with SessionLocal() as db:
        art = db.query(
            ArtifactModel.artifact_id, ArtifactModel.user_id, ArtifactModel.deleted_at,
            ArtifactModel.filename, ArtifactModel.mime_type, ArtifactModel.size_bytes,
            ArtifactModel.summary, ArtifactModel.extra_data, ArtifactModel.parse_error,
            # Whether there is text, not the text: it can be megabytes.
            func.coalesce(ArtifactModel.parsed_text != "", False).label("has_parsed_text"),
        ).filter(ArtifactModel.artifact_id == file_id).first()
        if art is None or art.deleted_at is not None:
            return None
        if user_id and art.user_id != user_id:
            return None

        return {
            "file_id": art.artifact_id,
            "filename": art.filename,
            "name": art.filename,
            "mime_type": art.mime_type,
            "size_bytes": art.size_bytes,
            "summary": art.summary or "",
            "source": infer_source(art),
            "parse_error": art.parse_error,
            "has_parsed_text": bool(art.has_parsed_text),
        }

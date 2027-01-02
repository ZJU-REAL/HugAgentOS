"""Shared helpers for reading artifact contents and classifying them by source.

All functions are defensive: they return empty/None on failure so callers
(hooks, tools) can degrade gracefully without wrapping every call in try/except.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from core.foundation.db import engine as db_engine
from core.foundation.db.models import Artifact
from core.foundation.infra.exceptions import StorageError
from core.foundation.infra.failures import record_best_effort_failure
from core.foundation.infra.time import utc_now
from core.workspace.files import storage as object_storage
from core.workspace.files.artifacts import lookup
from core.workspace.files.artifacts.local_reference import authorized_reference, is_local_file_ref
from core.workspace.files.artifacts.space_rows import is_space_key
from core.workspace.files.artifacts.summary import build_summary_from_text
from core.workspace.files.constants import SOURCE_AI_GENERATED, SOURCE_USER_UPLOAD
from core.workspace.files.content.parsers import file_parser
from core.workspace.files.storage.entries import object_stamp
from sqlalchemy import func
from sqlalchemy.orm.attributes import flag_modified

logger = logging.getLogger(__name__)

# A file that could not be parsed is not downloaded and parsed again for this long. Short, so
# that fixing the parser settings shows soon.
_PARSE_RETRY_SECONDS = 60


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
    row_key, filename = None, fallback_filename
    try:
        with db_engine.SessionLocal() as db:
            row = (
                db.query(Artifact.storage_key, Artifact.filename)
                .filter(Artifact.artifact_id == file_id)
                .first()
            )
        if row is not None and row.storage_key:
            row_key, filename = row.storage_key, row.filename or filename
    except Exception as e:
        logger.warning(f"Artifact lookup: DB query failed for {file_id}: {e}")
    try:
        return lookup.stored_object(file_id, row_key, filename)
    except Exception as fallback_error:
        record_best_effort_failure(
            "core.workspace.files.artifacts.reader:resolve_artifact_storage", fallback_error
        )
    return row_key, filename


def content_identity(file_id: str) -> Optional[Tuple[str, Optional[str]]]:
    """What the stored bytes of a file are known by, or None when that cannot be told.

    Equal identities mean equal bytes: a storage key is written once, except in a space, where
    the object's stamp tells its versions apart. Files on a user's machine have none.
    """
    if is_local_file_ref(file_id):
        return None
    key, _filename = resolve_artifact_storage(file_id)
    if not key:
        return None
    if not is_space_key(key):
        return key, None
    try:
        info = object_storage.get_storage().stat_object(key)
    except Exception as exc:  # noqa: BLE001 - the read itself reports a storage failure
        logger.warning("artifact_reader: stat failed for %s: %s", file_id, exc)
        return None
    return (key, object_stamp(info)) if info is not None else None


def fetch_parsed_text(
    file_id: str,
    user_id: Optional[str] = None,
    *,
    prefetched_bytes: Optional[bytes] = None,
) -> str:
    """Return the artifact's parsed text, populating Artifact.parsed_text on miss.

    Returns "" on any failure (missing, deleted, unauthorized, parse error). Parse errors are
    persisted to Artifact.parse_error, and the same content is not tried again for a minute.
    ``prefetched_bytes`` saves callers that already downloaded the file (read_artifact's
    sheet/slide probes) a second storage round-trip.
    """
    if not file_id:
        return ""
    if is_local_file_ref(file_id):
        return _live_text(file_id, user_id)

    with db_engine.SessionLocal() as db:
        art = (
            db.query(
                Artifact.user_id,
                Artifact.deleted_at,
                Artifact.parsed_text,
                Artifact.storage_key,
                Artifact.filename,
                Artifact.extra_data,
            )
            .filter(Artifact.artifact_id == file_id)
            .first()
        )
    if art is None or art.deleted_at is not None:
        return ""
    if user_id and art.user_id != user_id:
        logger.warning(
            f"artifact_reader: user {user_id} denied access to {file_id} (owner={art.user_id})"
        )
        return ""

    stamp = None
    if is_space_key(art.storage_key):
        # The file keeps changing under the same key; a parse is good for the bytes it was made from.
        info = object_storage.get_storage().stat_object(art.storage_key)
        if info is None:
            return ""
        stamp = object_stamp(info)
    extra = art.extra_data or {}
    if art.parsed_text and stamp == extra.get("parsed_stamp"):
        return art.parsed_text
    if _failed_lately(extra.get("parse_failed") or {}, art.storage_key, stamp):
        return ""

    # Downloading and parsing may take minutes; no connection is held meanwhile.
    parse = _parse(file_id, art.storage_key, art.filename or "file", stamp, prefetched_bytes)
    _save_parse(file_id, parse)
    return parse.text


def _live_text(file_id: str, user_id: Optional[str]) -> str:
    """Text of a file on the user's machine, which never uses the parsed-text cache."""
    item = authorized_reference(file_id, user_id)
    if not item:
        return ""
    try:
        return file_parser.parse_file(Path(item["path"]).read_bytes(), item["name"]) or ""
    except (OSError, RuntimeError, ValueError):
        return ""


@dataclass(frozen=True)
class _Parse:
    """What one attempt to parse a stored object gave."""

    storage_key: str
    stamp: Optional[str]  # which version of a space file was read
    text: str = ""
    error: Optional[str] = None
    unparsable: bool = False  # the object was read and holds no text


def _failed_lately(failed: Dict[str, Any], storage_key: str, stamp: Optional[str]) -> bool:
    """Whether these very bytes were found unparsable less than a minute ago."""
    return (
        failed.get("key") == storage_key
        and failed.get("stamp") == stamp
        and 0 <= time.time() - failed.get("at", 0) < _PARSE_RETRY_SECONDS
    )


def _parse(
    file_id: str, storage_key: str, filename: str, stamp: Optional[str], content: Optional[bytes]
) -> _Parse:
    text, error, unread = "", None, False
    try:
        if content is None:
            content = object_storage.get_storage().download_bytes(storage_key)
        text = file_parser.parse_file(content, filename) or ""
    except (StorageError, RuntimeError) as e:
        error = f"{type(e).__name__}: {e}"
        unread = isinstance(e, StorageError)  # nothing learned about the file itself
        logger.warning(f"artifact_reader: parse failed for {filename} ({file_id}): {error}")
    except Exception as e:
        logger.warning(f"artifact_reader: unexpected parse error for {filename} ({file_id}): {e}")
    return _Parse(storage_key, stamp, text, error, unparsable=not text and not unread)


def _save_parse(file_id: str, parse: _Parse) -> None:
    """Record a parse on the row, unless the file was replaced or deleted meanwhile."""
    with db_engine.SessionLocal() as db:
        art = (
            db.query(Artifact)
            .filter(
                Artifact.artifact_id == file_id,
                Artifact.storage_key == parse.storage_key,
                Artifact.deleted_at.is_(None),
            )
            .with_for_update()
            .first()
        )
        if art is None:
            return
        extra = dict(art.extra_data or {})
        if parse.unparsable:
            flag_modified(
                art, "updated_at"
            )  # reading a file does not change it; editors compare this time
            extra["parse_failed"] = {
                "key": parse.storage_key,
                "stamp": parse.stamp,
                "at": time.time(),
            }
        elif parse.text:
            extra.pop("parse_failed", None)
        if parse.error is not None:
            art.parse_error = parse.error[:500]
        elif parse.text:
            art.parsed_text = parse.text
            art.parsed_at = utc_now()
            art.parse_error = None
            if parse.stamp:
                extra["parsed_stamp"] = parse.stamp
                art.summary = None
            if not art.summary:
                art.summary = _summary(file_id, parse.text, art)
        if extra != (art.extra_data or {}):
            art.extra_data = extra
        db.commit()


def _summary(file_id: str, text: str, art: Artifact) -> Optional[str]:
    try:
        return build_summary_from_text(text, art.filename or "file", art.mime_type or "")
    except Exception as e:
        logger.debug("artifact_reader: summary derivation failed for %s: %s", file_id, e)
        return art.summary


def load_artifact_meta(file_id: str, user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Return lightweight artifact metadata (no parsed_text), or None if inaccessible."""
    if not file_id:
        return None
    if is_local_file_ref(file_id):
        item = authorized_reference(file_id, user_id)
        if not item:
            return None
        return {
            "file_id": file_id,
            "filename": item["name"],
            "name": item["name"],
            "mime_type": item["mime_type"],
            "size_bytes": item["size"],
            "summary": "",
            "source": SOURCE_AI_GENERATED,
            "parse_error": None,
            "has_parsed_text": False,
        }

    with db_engine.SessionLocal() as db:
        art = (
            db.query(
                Artifact.artifact_id,
                Artifact.user_id,
                Artifact.deleted_at,
                Artifact.filename,
                Artifact.mime_type,
                Artifact.size_bytes,
                Artifact.summary,
                Artifact.extra_data,
                Artifact.parse_error,
                # Whether there is text, not the text: it can be megabytes.
                func.coalesce(Artifact.parsed_text != "", False).label("has_parsed_text"),
            )
            .filter(Artifact.artifact_id == file_id)
            .first()
        )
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

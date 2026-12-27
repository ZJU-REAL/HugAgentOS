"""Artifact store with local / OSS dual-mode support."""

from __future__ import annotations

import json
import logging
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from uuid import uuid4

from core.infra.time import utc_now

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
_STORAGE_BASE = os.getenv("STORAGE_PATH", "").strip()
_BASE_DIR = Path(_STORAGE_BASE).expanduser() if _STORAGE_BASE else (_PROJECT_ROOT / "result")
_STORE_DIR = (_BASE_DIR / "artifacts").resolve()

_RECORDS_DIRNAME = "records"
_LEGACY_INDEX_NAME = "index.json"
_SHARD_LEN = 2
_OSS_RECORD_PREFIX = "artifacts/_records"
_OSS_LEGACY_INDEX_KEY = "artifacts/_index.json"
_REMOTE_STORAGE_TYPES = ("s3", "oss", "obs")


def _storage_type() -> str:
    return os.getenv("STORAGE_TYPE", "local").lower()


def _is_remote() -> bool:
    return _storage_type() in _REMOTE_STORAGE_TYPES


def _get_oss_storage():
    from core.files.storage import get_storage

    return get_storage()


def _now_iso() -> str:
    return utc_now().isoformat()


def _ensure_store() -> None:
    _STORE_DIR.mkdir(parents=True, exist_ok=True)


def _shard(file_id: str) -> str:
    return file_id[:_SHARD_LEN]


def _legacy_index_path() -> Path:
    return _STORE_DIR / _LEGACY_INDEX_NAME


def _record_path(file_id: str) -> Path:
    return _STORE_DIR / _RECORDS_DIRNAME / _shard(file_id) / f"{file_id}.json"


def _record_oss_key(file_id: str) -> str:
    return f"{_OSS_RECORD_PREFIX}/{_shard(file_id)}/{file_id}.json"


def _read_record(file_id: str) -> Optional[Dict[str, Any]]:
    try:
        raw = _record_path(file_id).read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        item = json.loads(raw)
    except ValueError:
        logger.warning("Artifact record is not valid JSON: %s", file_id)
        return None
    return item if isinstance(item, dict) else None


def _ensure_bucket(path: Path) -> None:
    buckets = process_state().known_buckets
    if path in buckets:
        return
    path.mkdir(parents=True, exist_ok=True)
    buckets.add(path)


def _write_record_local(item: Dict[str, Any]) -> str:
    path = _record_path(str(item["file_id"]))
    _ensure_bucket(path.parent)
    text = json.dumps(item, ensure_ascii=False)
    tmp = path.with_name(f".{path.name}.{uuid4().hex}")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return text


def _write_record(item: Dict[str, Any]) -> None:
    file_id = str(item["file_id"])
    if _is_remote():
        text = json.dumps(item, ensure_ascii=False)
        _get_oss_storage().upload_bytes(text.encode("utf-8"), _record_oss_key(file_id))
    _write_record_local(item)


def migrate_legacy_index() -> int:
    """Split a legacy monolithic ``index.json`` into per-artifact records."""
    legacy = _legacy_index_path()
    if not legacy.exists():
        return 0
    try:
        raw = legacy.read_text(encoding="utf-8")
        data = json.loads(raw) if raw.strip() else {}
    except (OSError, ValueError) as exc:
        logger.error("Legacy artifact index unreadable, not migrating: %s", exc)
        return 0
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        logger.error("Legacy artifact index has no 'files' map, not migrating")
        return 0

    written = 0
    for file_id, item in files.items():
        if not isinstance(item, dict) or not file_id or _record_path(str(file_id)).exists():
            continue
        item.setdefault("file_id", file_id)
        _write_record_local(item)
        written += 1

    retired = legacy.with_suffix(legacy.suffix + ".migrated")
    legacy.replace(retired)
    logger.info("Artifact index migrated to per-record files: %d written, %d total, legacy kept at %s", written, len(files), retired)
    return written


def _has_records() -> bool:
    return any((_STORE_DIR / _RECORDS_DIRNAME).glob("*/*.json"))


def restore_records_from_oss() -> int:
    """Rebuild the local record files from the OSS mirror."""
    if not _is_remote():
        return 0
    storage = _get_oss_storage()
    restored = 0
    for key in storage.list_keys(_OSS_RECORD_PREFIX):
        file_id = Path(key).stem
        if not file_id or _record_path(file_id).exists():
            continue
        try:
            item = json.loads(storage.download_bytes(key).decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Skipping unreadable OSS artifact record %s: %s", key, exc)
            continue
        if isinstance(item, dict):
            _write_record_local(item)
            restored += 1
    try:
        blob = storage.download_bytes(_OSS_LEGACY_INDEX_KEY)
    except Exception:  # noqa: BLE001
        blob = None
    if blob:
        _legacy_index_path().write_bytes(blob)
        restored += migrate_legacy_index()
    logger.info("Restored %d artifact records from OSS", restored)
    return restored


def _record_artifact(item: Dict[str, Any]) -> None:
    _write_record(item)


def move_artifact(item: Dict[str, Any], storage_key: str) -> None:
    """The registered file now lives at ``storage_key``; its original object is dropped."""
    _write_record({**item, "path": None, "storage_key": storage_key})
    try:
        if item.get("path"):
            Path(str(item["path"])).unlink(missing_ok=True)
        else:
            _get_oss_storage().delete(item["storage_key"])
    except Exception:  # noqa: BLE001 - a leftover object is harmless
        logger.warning("Failed to delete the registered copy of %s", item["file_id"], exc_info=True)


def _persist_artifact(
    *,
    name: str,
    mime_type: str,
    ext: str,
    size: int,
    metadata: Optional[Dict[str, Any]],
    remote_upload: Callable[[Any, str], None],
    local_write: Callable[[Path], None],
    remote_label: str,
    local_label: str,
) -> Dict[str, Any]:
    file_id = uuid4().hex
    filename = f"{file_id}.{ext}" if ext else file_id
    storage_key = f"artifacts/{filename}"
    local_path: Optional[str] = None
    if _is_remote():
        try:
            remote_upload(_get_oss_storage(), storage_key)
            logger.info("%s: %s", remote_label, storage_key)
        except Exception as exc:
            logger.error("Failed to upload artifact to OSS: %s", exc)
            raise
    else:
        abs_path = (_STORE_DIR / filename).resolve()
        _ensure_store()
        local_write(abs_path)
        logger.info("%s: %s", local_label, abs_path)
        local_path = str(abs_path)
    item: Dict[str, Any] = {
        "file_id": file_id, "name": name, "mime_type": mime_type, "size": size,
        "path": local_path, "storage_key": storage_key,
        "created_at": _now_iso(), "metadata": metadata or {},
    }
    _record_artifact(item)
    return item


def save_artifact_bytes(
    *,
    content: bytes,
    name: str,
    mime_type: str = "application/octet-stream",
    extension: str = "",
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Persist byte content and return a metadata dict containing file_id / storage_key."""
    ext = extension.strip().lstrip(".")
    if "svg" in mime_type.lower() or ext.lower() == "svg":
        try:
            from core.files.content.svg_fit import fit_svg_viewbox

            content = fit_svg_viewbox(content)
        except Exception as exc:
            logger.warning("svg viewBox auto-fit skipped: %s", exc)
    return _persist_artifact(
        name=name, mime_type=mime_type, ext=ext, size=len(content), metadata=metadata,
        remote_upload=lambda storage, key: storage.upload_bytes(content, key),
        local_write=lambda abs_path: abs_path.write_bytes(content),
        remote_label="Artifact uploaded to OSS", local_label="Artifact saved locally",
    )


def save_artifact_file(
    *,
    file_path: str | Path,
    name: str,
    mime_type: str = "application/octet-stream",
    extension: str = "",
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Persist a local file without loading its binary content into memory (except SVG auto-fit)."""
    source = Path(file_path).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Artifact source file not found: {source}")
    ext = extension.strip().lstrip(".")
    if "svg" in mime_type.lower() or ext.lower() == "svg":
        return save_artifact_bytes(content=source.read_bytes(), name=name, mime_type=mime_type, extension=ext, metadata=metadata)
    return _persist_artifact(
        name=name, mime_type=mime_type, ext=ext, size=source.stat().st_size, metadata=metadata,
        remote_upload=lambda storage, key: storage.upload(str(source), key),
        local_write=lambda abs_path: shutil.copyfile(source, abs_path),
        remote_label="Artifact file uploaded to OSS", local_label="Artifact file saved locally",
    )


def get_artifact(file_id: str) -> Optional[Dict[str, Any]]:
    """Look up artifact metadata by file_id."""
    if not file_id or any(c in file_id for c in ("/", "\\", "\x00")) or file_id in (".", ".."):
        return None
    item = _read_record(file_id)
    if item is None and _is_remote():
        storage, key = _get_oss_storage(), _record_oss_key(file_id)
        if storage.exists(key):
            item = json.loads(storage.download_bytes(key).decode("utf-8"))
            if not isinstance(item, dict) or item.get("file_id") != file_id:
                raise ValueError("Invalid persisted artifact record")
            _write_record_local(item)
    if item is None:
        return None
    if (item.get("metadata") or {}).get("source") == "local_project_reference":
        from core.files.artifacts.local_reference import resolve_project_reference

        return resolve_project_reference(item)
    if local_path := item.get("path"):
        path = Path(str(local_path))
        return item if (path.exists() and path.is_file()) else None
    return item if item.get("storage_key") else None


def prepare_records() -> int:
    """Bring the local record set up to date from legacy index or OSS mirror."""
    _ensure_store()
    written = migrate_legacy_index()
    return written if (written or _has_records()) else restore_records_from_oss()


@dataclass
class StoreState:
    known_buckets: set = field(default_factory=set)


_STATE = StoreState()


def process_state() -> StoreState:
    return _STATE

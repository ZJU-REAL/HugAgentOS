"""Shared model/file contracts without execution-layer dependencies."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional

from core.foundation.infra.exceptions import StorageError
from core.workspace.files import storage as object_storage
from core.workspace.files.artifacts import reader
from core.workspace.files.artifacts.local_reference import authorized_reference, is_local_file_ref

logger = logging.getLogger(__name__)


def is_image(f: Dict[str, Any]) -> bool:
    mime = (f.get("mime_type") or "").lower()
    return mime.startswith("image/")

def download_artifact_bytes(
    file_id: str,
    fallback_name: str,
    log_prefix: str,
    user_id: Optional[str] = None,
) -> Optional[bytes]:
    """An artifact's raw bytes, or None on any failure (logged at WARNING).

    Used by the image and xlsx-preview hook branches, which need bytes, not parsed text.

    With ``user_id``, ownership is checked before any storage round-trip: hooks take
    ``file_id`` from the client-supplied ``request.attachments[]``, and no earlier boundary
    re-verifies it, so a forged id would otherwise put another user's file into the agent's
    context. (``fetch_parsed_text`` does the same check for parsed text.)

    ``user_id=None`` trusts the caller; only for probes in
    ``core.agent.tools.reading.read_artifact_tool`` gated downstream by ``fetch_parsed_text(user_id=...)``.
    """
    if user_id:
        meta = reader.load_artifact_meta(file_id, user_id=user_id)
        if meta is None:
            logger.warning(
                "%s: artifact %s denied for user %s (not owner / missing / deleted)",
                log_prefix,
                file_id,
                user_id,
            )
            return None

    if is_local_file_ref(file_id):
        item = authorized_reference(file_id, user_id)
        if not item:
            return None
        try:
            return Path(item["path"]).read_bytes()
        except OSError:
            return None

    storage_key, _ = reader.resolve_artifact_storage(file_id, fallback_name)
    if not storage_key:
        return None

    try:
        return object_storage.get_storage().download_bytes(storage_key)
    except StorageError as e:
        logger.warning(f"{log_prefix}: storage download failed for {file_id}: {e}")
        return None
    except Exception as e:
        logger.warning(f"{log_prefix}: unexpected download error for {file_id}: {e}")
        return None

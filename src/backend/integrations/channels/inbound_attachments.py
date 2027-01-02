"""Channel attachments responsibilities."""
from __future__ import annotations
import mimetypes
from typing import Any, Dict, List
from integrations.channels.protocol import InboundMsg
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import Artifact
from core.foundation.db.threads import run_in_session
from integrations.channels.models import ChannelConnection
import logging
from integrations.channels.constants import MAX_INBOUND_FILE_BYTES
logger = logging.getLogger(__name__)

def _store(db, owner_id, content, name, mime, chat_id, channel_id) -> str:
    from core.workspace.files.artifacts.service import Upload, store_bytes_as_artifact

    art = store_bytes_as_artifact(
        db,
        Upload(owner_id, name, mime, chat_id, extra={"source": "channel_upload", "channel_id": channel_id}),
        content,
    )
    return art.artifact_id


async def ingest_attachments(
    adapter, conn: ChannelConnection, owner_id: str, chat_id: str, msg: InboundMsg
) -> List[Dict[str, Any]]:
    """Download inbound attachments → store as Artifacts (mirrors /v1/file/upload) → return uploaded_files items.

    Each item contains metadata only. Parsing is deferred to the shared
    file-context/read_artifact path and cached on first use.
    """
    download = getattr(adapter, "download_resource", None)
    if download is None or not msg.attachments:
        return []

    out: List[Dict[str, Any]] = []
    for att in msg.attachments:
        try:
            content = await download(conn, msg, att)
            if not content or len(content) > MAX_INBOUND_FILE_BYTES:
                continue
            name = att.get("name") or "file.bin"
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            artifact_id = await run_in_session(
                _store, owner_id, content, name, mime, chat_id, conn.channel_id
            )
            out.append({
                "file_id": artifact_id,
                "download_url": f"/files/{artifact_id}",
                "name": name,
                "mime_type": mime,
            })
        except Exception:  # noqa: BLE001
            logger.exception("[channels] 入站附件处理失败 key=%s", att.get("key"))
    return out


def load_generated_files(artifacts: List[Dict[str, Any]]):
    """Read the bytes of artifact files generated this turn; returns a list of (content, name, mime) for pushing back (best-effort)."""
    if not artifacts:
        return []
    from core.workspace.files.storage import get_storage

    ids = [art.get("file_id") for art in artifacts if art.get("file_id")]
    if not ids:
        return []
    # Read the rows in one query and close the session before any storage download.
    with SessionLocal() as db:
        rows = {
            row.artifact_id: (row.storage_key, row.filename, row.mime_type)
            for row in db.query(Artifact).filter(Artifact.artifact_id.in_(ids))
        }
    storage = get_storage()
    files = []
    for art in artifacts:
        fid = art.get("file_id")
        if not fid or fid not in rows:
            continue
        storage_key, filename, mime_type = rows[fid]
        if not storage_key:
            continue
        try:
            content = storage.download_bytes(storage_key)
        except Exception:  # noqa: BLE001
            logger.warning("[channels] 产物下载失败 %s", fid, exc_info=True)
            continue
        files.append((content, filename or art.get("name") or fid,
                      mime_type or "application/octet-stream"))
    return files

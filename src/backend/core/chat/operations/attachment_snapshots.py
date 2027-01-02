"""Remove a deleted chat's upload snapshots once no live chat still shows them.

Every upload is stored twice: the artifact is the chat's immutable snapshot and My Space holds
the editable working copy. The snapshot belongs to the conversation, so deleting the chat frees
it — unless a fork (forks copy message attachments by ``file_id``, also across users) is alive.
The My Space copy is never touched here.
"""
from __future__ import annotations

import logging

from sqlalchemy import false, or_

from core.foundation.db.models import Artifact, ChatMessage, ChatSession
from core.foundation.infra.time import utc_now

logger = logging.getLogger(__name__)


def _attachment_ids(attachments) -> set[str]:
    return {item.get("file_id") for item in attachments or []
            if isinstance(item, dict) and item.get("file_id")}


def _fork_family(db, root: str) -> set[str]:
    """``root`` plus every chat forked from it, transitively (deleted ones included)."""
    family, frontier = {root}, {root}
    source = ChatSession.extra_data["fork"]["source_chat_id"].as_string()
    while frontier:
        frontier = {
            chat_id for (chat_id,) in db.query(ChatSession.chat_id).filter(source.in_(sorted(frontier)))
        } - family
        family |= frontier
    return family


def _shown_ids(db, family: set[str]) -> set[str]:
    """Attachments that the live chats of a fork family show."""
    rows = db.query(ChatMessage.extra_data["attachments"]).join(
        ChatSession, ChatSession.chat_id == ChatMessage.chat_id,
    ).filter(ChatSession.chat_id.in_(sorted(family)), ChatSession.deleted_at.is_(None))
    return {file_id for (attachments,) in rows for file_id in _attachment_ids(attachments)}


def release_chat_snapshots(db, chat_id: str, storage) -> list[str]:
    """Soft-delete and free the upload snapshots of ``chat_id`` that no live chat still shows.

    Covers the chat's own uploads and, when the chat is a fork, the originals it shows whose
    owning chat is already gone. Returns the released artifact ids.
    """
    shown = set()
    for (attachments,) in db.query(ChatMessage.extra_data["attachments"]).filter(ChatMessage.chat_id == chat_id):
        shown |= _attachment_ids(attachments)
    candidates = db.query(Artifact).filter(
        Artifact.deleted_at.is_(None),
        or_(Artifact.chat_id == chat_id, Artifact.artifact_id.in_(shown) if shown else false()),
    ).all()
    released, still_shown = [], {}
    for artifact in candidates:
        if (artifact.extra_data or {}).get("source") != "user_upload" or not artifact.chat_id:
            continue
        root = artifact.chat_id
        if root not in still_shown:
            still_shown[root] = _shown_ids(db, _fork_family(db, root))
        if artifact.artifact_id in still_shown[root]:
            continue
        artifact.deleted_at = utc_now()
        released.append((artifact.artifact_id, artifact.storage_key))
    db.commit()
    for artifact_id, key in released:
        try:
            storage.delete(key)
        except Exception:  # the row is already gone from every listing; a leftover object is harmless
            logger.warning("Failed to delete snapshot object for %s", artifact_id, exc_info=True)
    return [artifact_id for artifact_id, _ in released]

"""Create the missing artifact rows of files that only old messages mention."""

import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Set

from core.foundation.db.models import Artifact, ChatMessage, ChatSession
from core.workspace.files.artifacts import lookup
from core.workspace.files.artifacts.refs import (
    MissingArtifactObject,
    extract_file_refs,
    infer_artifact_type,
    require_artifact_storage_key,
)
from core.workspace.files.edition import artifact_scope_fields
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
_BACKFILL_BATCH = 500


@dataclass(frozen=True)
class _Mention:
    """A file as a message mentions it."""

    chat_id: str
    project_id: Optional[str]
    ref: Dict[str, Any]


def _message_refs(role: str, tool_calls: Any, extra_data: Any) -> Iterator[Dict[str, Any]]:
    """The files of one message.

    Messages written under the strict ``pin_to_workspace`` regime
    (``extra_data.workspace_files`` is present, even as ``[]``): trust
    ``extra_data.artifacts`` only. Their ``tool_calls[].result`` carry every transient
    file the agent emitted but did not pin. Older messages are also scraped from
    ``tool_calls[].result`` so old chats keep their files. User attachments
    (``extra_data.attachments``) are always scraped.
    """
    extra = extra_data if isinstance(extra_data, dict) else {}
    if role == "assistant" and extra.get("workspace_files") is None:
        for call in tool_calls or []:
            yield from extract_file_refs(call.get("result"))
    for key in ("artifacts", "attachments"):
        for item in extra.get(key) or []:
            yield from extract_file_refs(item)


def _mentions(db: Session, user_id: str) -> List[_Mention]:
    """The first mention of every file in the user's live chats.

    A heavy account carries hundreds of MB of ``tool_calls``/``metadata`` JSON, so at most a
    batch is held at a time. Nothing else may touch this Session while the server-side cursor
    is open.
    """
    rows = (
        db.query(
            ChatMessage.chat_id,
            ChatMessage.role,
            ChatMessage.tool_calls,
            ChatMessage.extra_data,
            ChatSession.project_id,
        )
        .join(ChatSession, ChatMessage.chat_id == ChatSession.chat_id)
        .filter(
            ChatSession.user_id == user_id,
            ChatSession.deleted_at.is_(None),
            ChatMessage.role.in_(["assistant", "user"]),
        )
        .yield_per(_BACKFILL_BATCH)
    )
    found: Dict[str, _Mention] = {}
    for chat_id, role, tool_calls, extra_data, project_id in rows:
        for ref in _message_refs(role, tool_calls, extra_data):
            found.setdefault(ref["file_id"], _Mention(chat_id, project_id, ref))
    return list(found.values())


def _known_ids(db: Session, file_ids: List[str]) -> Set[str]:
    """Those that have a row, whoever owns it.

    ``artifact_id`` is a global primary key, so a content-hash id owned by another user would slip
    past a user-filtered set and fail the INSERT. Looked up by candidate id, because a scan of
    every id grows with the whole install.
    """
    known: Set[str] = set()
    for start in range(0, len(file_ids), _BACKFILL_BATCH):
        batch = file_ids[start : start + _BACKFILL_BATCH]
        known.update(
            row[0] for row in db.query(Artifact.artifact_id).filter(Artifact.artifact_id.in_(batch))
        )
    return known


class _ProjectScopes:
    """Scope columns per project. A chat with no project only ever resolves to the empty scope,
    so those skip the lookup (one ChatSession round-trip per message)."""

    def __init__(self, db: Session):
        self._db = db
        self._fields: Dict[Optional[str], Dict[str, Optional[str]]] = {
            None: artifact_scope_fields(None)
        }

    def of(self, mention: _Mention) -> Dict[str, Optional[str]]:
        from core.workspace.projects.edition import project_scope_from_chat_id

        project_id = mention.project_id or None
        if project_id not in self._fields:
            scope = project_scope_from_chat_id(self._db, mention.chat_id)
            self._fields[project_id] = artifact_scope_fields(scope)
        return self._fields[project_id]


def _insert(db: Session, user_id: str, mention: _Mention, scope_fields: Dict[str, Any]) -> None:
    """One row in its own SAVEPOINT: a residual collision (cross-process race, or a duplicate id
    we couldn't see) rolls back only this row, never the whole batch."""
    ref = mention.ref
    file_id, size = ref["file_id"], ref.get("size", 0) or 0
    with db.begin_nested():
        db.add(
            Artifact(
                artifact_id=file_id,
                chat_id=mention.chat_id,
                user_id=user_id,
                type=infer_artifact_type(ref["mime_type"]),
                title=ref["name"],
                filename=ref["name"],
                size_bytes=max(size, 1),
                mime_type=ref["mime_type"],
                storage_key=require_artifact_storage_key(
                    file_id, ref.get("storage_key"), filename=ref["name"], size=size
                ),
                storage_url=ref.get("url", ""),
                extra_data={"source": "backfill"},
                **scope_fields,
            )
        )


def _registry_unreadable(file_id: str) -> bool:
    """Key lookups treat a failed registry read as "not registered"; here the two differ."""
    try:
        lookup.get_artifact(file_id)
    except Exception:
        return True
    return False


def backfill_artifacts_from_messages(user_id: str, db: Session) -> int:
    """Scan historical messages for file references not yet in the Artifact table."""
    mentions = _mentions(db, user_id)
    if not mentions:
        return 0
    known = _known_ids(db, [mention.ref["file_id"] for mention in mentions])
    scopes = _ProjectScopes(db)
    created, unresolved = 0, False
    for mention in mentions:
        file_id = mention.ref["file_id"]
        if file_id in known:
            continue
        scope_fields = scopes.of(mention)
        try:
            _insert(db, user_id, mention, scope_fields)
            created += 1
        except IntegrityError:
            logger.debug("backfill skip dup %s", file_id, exc_info=True)
        except MissingArtifactObject:
            # The storage answered that there is no such object: asking again on every start
            # rescans the account's whole history for nothing.
            if _registry_unreadable(file_id):
                unresolved = True
            logger.warning("backfill file no longer exists artifact=%s", file_id)
        except Exception:
            unresolved = True
            logger.warning("backfill storage reference remains unresolved artifact=%s", file_id)

    if created:
        try:
            db.commit()
            logger.info("backfill_artifacts: created %d for user %s", created, user_id)
        except Exception:
            # Re-raise: the caller must not stamp the "already backfilled" marker
            # on a run whose rows never landed, or the user loses them for good.
            db.rollback()
            raise
    if unresolved:
        raise RuntimeError("Historical artifact references remain unresolved; retry required")
    return created

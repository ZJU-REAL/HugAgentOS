"""What a chat share freezes beyond the transcript: tool-call records and output files.

The transcript text comes from the browser, as it always has. Tool records and
files do not: the browser's history copy of a tool result is clipped, and a file
list from the browser could name any file id. So both are read here from the
stored messages of a chat the sharer can open:

- a tool record is the message's stored ``tool_calls`` (bounded for the share
  page) plus the text/tool order from ``metadata.segments``. Thinking is never
  shared: neither the model's own thinking nor a sub-agent's thinking steps.
- a file is kept only if the stored message references its id, the sharer may
  read it, and it lives in server storage. A visitor later downloads it through
  the share link, which checks the file against this frozen list.
"""

from __future__ import annotations

import json
from typing import Any, Optional
from uuid import uuid4

from core.chat.service import ChatService
from core.foundation.db.models import ChatMessage
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.foundation.infra.text.text_bounds import bound_result_for_display
from core.workspace.files import storage
from core.workspace.files.artifacts.local_reference import is_registered_reference
from core.workspace.files.artifacts.lookup import find_artifact_item
from core.workspace.files.artifacts.space_rows import is_space_key
from core.workspace.files.edition import can_access_artifact_metadata

# The share page shows full tool records, but a single result is still bounded:
# one ``read_file`` can return megabytes, and the whole share lives in Redis.
SHARE_STRING_MAX = 20_000
SHARE_TOOL_TOTAL_MAX = 100_000
SHARE_PAYLOAD_MAX_BYTES = 4 * 1024 * 1024
_FROZEN_KEY = "storage_key"  # server-only field of a shared file: the copy the link serves
_SHARE_NOTE = "分享页只保留了这一部分"

# Fields of a stored tool call a visitor sees. Anything else the runtime adds to
# a tool-call entry stays private unless it is added here on purpose.
_TOOL_FIELDS = (
    "tool_id",
    "tool_name",
    "tool_display_name",
    "tool_args",
    "result",
    "status",
    "started_at",
    "duration_ms",
    "subagent_name",
    "scope",
)
_SUB_STEP_FIELDS = ("kind", "toolId", "name", "displayName", "input", "output", "status", "text")


def _shared_tool_call(call: dict) -> dict:
    out = {key: call[key] for key in _TOOL_FIELDS if key in call}
    sub_steps = call.get("sub_steps", call.get("subSteps"))
    if isinstance(sub_steps, list):
        out["sub_steps"] = [
            {key: step[key] for key in _SUB_STEP_FIELDS if key in step}
            for step in sub_steps
            if isinstance(step, dict) and step.get("kind") != "thinking"
        ]
    bounded, _ = bound_result_for_display(
        out,
        string_max=SHARE_STRING_MAX,
        total_max=SHARE_TOOL_TOTAL_MAX,
        note=_SHARE_NOTE,
    )
    return bounded


def _tool_record(row: Any) -> Optional[dict]:
    calls = row.tool_calls if isinstance(row.tool_calls, list) else []
    if not calls:
        return None
    # Keep every entry, even non-dict ones, so the segment indexes still line up.
    shared_calls = [_shared_tool_call(call) if isinstance(call, dict) else {} for call in calls]
    extra = row.extra_data if isinstance(row.extra_data, dict) else {}
    segments = extra.get("segments")
    shared_segments = (
        [seg for seg in segments if isinstance(seg, dict) and seg.get("type") in ("text", "tool")]
        if isinstance(segments, list)
        else None
    )
    return {"tool_calls": shared_calls, "segments": shared_segments}


def _message_references(row: Any) -> str:
    return json.dumps([row.tool_calls, row.extra_data], ensure_ascii=False, default=str)


def _shared_file(db: Any, user_id: str, file_id: str, referenced: str) -> Optional[dict]:
    # Substring, not a parsed walk: tool results are often JSON text inside a
    # string field. The access check below is the boundary; this only keeps the
    # list to files this message actually produced or carried.
    if not file_id or file_id not in referenced:
        return None
    item = find_artifact_item(file_id, db)
    if item is None:
        return None
    metadata = item.get("metadata") or {}
    # A file on the sharer's own computer has no copy a visitor could download.
    if metadata.get("deleted") or is_registered_reference(item):
        return None
    if metadata.get("origin") == "local":
        return None
    if not can_access_artifact_metadata(db, str(user_id), metadata):
        return None
    entry = {
        "file_id": file_id,
        "name": str(item.get("name") or file_id),
        "mime_type": str(item.get("mime_type") or "application/octet-stream"),
        "size": int(item.get("size") or 0),
    }
    if is_space_key(item.get("storage_key")):
        # The file goes on changing in its space; a public link keeps what was shared.
        entry[_FROZEN_KEY] = f"chat_share_files/{uuid4().hex}"
        storage.get_storage().copy_object(item["storage_key"], entry[_FROZEN_KEY])
    return entry


def build_share_extras(
    db: Any,
    *,
    user_id: str,
    chat_id: str,
    items: list[dict],
    include_tool_calls: bool,
    include_files: bool,
) -> list[dict]:
    """Return ``items`` with ``tool_record`` / ``files`` filled from stored messages.

    Items without a ``message_id`` of this chat (a reply not yet saved) keep only
    their text. ``message_id`` and ``file_ids`` are request-only and removed.
    """
    out = [
        {key: value for key, value in item.items() if key not in ("message_id", "file_ids")}
        for item in items
    ]
    if not (include_tool_calls or include_files):
        return out

    if ChatService(db).get_session_with_access(chat_id, str(user_id)) is None:
        raise ResourceNotFoundError(resource_type="chat_session", resource_id=chat_id)

    message_ids = {item.get("message_id") for item in items if item.get("message_id")}
    rows = (
        {
            row.message_id: row
            for row in db.query(ChatMessage)
            .filter(ChatMessage.chat_id == chat_id, ChatMessage.message_id.in_(message_ids))
            .all()
        }
        if message_ids
        else {}
    )

    for item, shared in zip(items, out):
        row = rows.get(item.get("message_id"))
        if row is None:
            continue
        if include_tool_calls and row.role == "assistant":
            record = _tool_record(row)
            if record:
                shared["tool_record"] = record
        if include_files:
            referenced = _message_references(row)
            files = []
            for file_id in dict.fromkeys(item.get("file_ids") or []):
                entry = _shared_file(db, user_id, str(file_id), referenced)
                if entry:
                    files.append(entry)
            if files:
                shared["files"] = files

    size = len(json.dumps(out, ensure_ascii=False, default=str).encode("utf-8"))
    if size > SHARE_PAYLOAD_MAX_BYTES:
        raise BadRequestError("分享内容太大，请少选几条记录，或不包含工具调用记录后再试")
    return out


def visitor_items(items: Any) -> Any:
    """The shared items as a visitor receives them: file entries without their storage keys."""
    if not isinstance(items, list):
        return items
    return [
        (
            {
                **item,
                "files": [
                    {k: v for k, v in entry.items() if k != _FROZEN_KEY} for entry in item["files"]
                ],
            }
            if isinstance(item, dict) and item.get("files")
            else item
        )
        for item in items
    ]


def frozen_file(entry: dict) -> Optional[dict]:
    """What the link serves for a file frozen at sharing time; ``None`` when the stored file itself is served."""
    if not entry.get(_FROZEN_KEY):
        return None
    return {**entry, "path": None}


def delete_frozen_files(payload: Any) -> None:
    for item in (payload or {}).get("items") or []:
        for entry in (item.get("files") if isinstance(item, dict) else None) or []:
            if entry.get(_FROZEN_KEY):
                storage.get_storage().delete(entry[_FROZEN_KEY])


def shared_file_entry(payload: dict, file_id: str) -> Optional[dict]:
    """The frozen file entry a share lets visitors download, if ``file_id`` is in it."""
    for item in payload.get("items") or []:
        for entry in (item.get("files") if isinstance(item, dict) else None) or []:
            if isinstance(entry, dict) and entry.get("file_id") == file_id:
                return entry
    return None

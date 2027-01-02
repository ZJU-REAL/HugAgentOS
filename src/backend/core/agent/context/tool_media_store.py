"""Content-addressed storage and batch hydration for tool-result media blobs."""

from __future__ import annotations

import base64
import hashlib
import logging
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import ToolMediaBlob
from sqlalchemy.dialects.postgresql import insert as pg_insert

logger = logging.getLogger(__name__)

STORED_SOURCE_TYPE = "stored"
MEDIA_UNAVAILABLE = (
    "[{media_type} media recorded in this history can no longer be loaded. Do not guess"
    " what it contained; read it again if you still need it.]"
)
_CACHE_MAX_BYTES = 32 * 1024 * 1024
_cache: "OrderedDict[str, str]" = OrderedDict()


def _cache_get(digest: str) -> Optional[str]:
    if (data := _cache.get(digest)) is not None:
        _cache.move_to_end(digest)
    return data


def _cache_put(digest: str, data_b64: str) -> None:
    if digest in _cache:
        return
    _cache[digest] = data_b64
    state = process_state()
    state.cache_bytes += len(data_b64)
    while state.cache_bytes > _CACHE_MAX_BYTES and len(_cache) > 1:
        _, evicted = _cache.popitem(last=False)
        state.cache_bytes -= len(evicted)


def _data_block(block: Mapping[str, Any], source: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"type": "data", "source": source}
    if block.get("name"):
        out["name"] = block["name"]
    return out


def is_stored(block: Any) -> bool:
    return (
        isinstance(block, Mapping)
        and isinstance(src := block.get("source"), Mapping)
        and src.get("type") == STORED_SOURCE_TYPE
    )


def media_type_of(block: Mapping[str, Any]) -> str:
    return (
        str(src.get("media_type") or "unknown")
        if isinstance(src := block.get("source"), Mapping)
        else "unknown"
    )


def unavailable_note(block: Mapping[str, Any]) -> Dict[str, Any]:
    return {"type": "text", "text": MEDIA_UNAVAILABLE.format(media_type=media_type_of(block))}


def store(block: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Persist a base64 media block to DB and return a content-addressed reference block."""
    source = block.get("source")
    if not isinstance(source, Mapping):
        return None
    data_b64 = source.get("data")
    media_type = str(source.get("media_type") or "application/octet-stream")
    if not isinstance(data_b64, str) or not data_b64:
        return None
    try:
        raw = base64.b64decode(data_b64)
    except Exception as exc:  # noqa: BLE001
        logger.error("[tool-media] undecodable base64 media (%s): %s", media_type, exc)
        return None

    digest = hashlib.sha256(raw).hexdigest()
    if _cache_get(digest) is None:
        try:
            _insert(digest, media_type, raw)
        except Exception as exc:  # noqa: BLE001
            logger.error("[tool-media] persist failed sha256=%s: %s", digest[:12], exc)
            return None
        _cache_put(digest, data_b64)
    return _data_block(
        block, {"type": STORED_SOURCE_TYPE, "media_type": media_type, "sha256": digest}
    )


def _insert(digest: str, media_type: str, raw: bytes) -> None:
    values = {"sha256": digest, "media_type": media_type, "data": raw, "size_bytes": len(raw)}
    with SessionLocal() as session:
        dialect = session.bind.dialect.name if session.bind is not None else ""
        stmt = (
            pg_insert(ToolMediaBlob).values(**values).on_conflict_do_nothing()
            if dialect == "postgresql"
            else ToolMediaBlob.__table__.insert().prefix_with("OR IGNORE").values(**values)
        )
        session.execute(stmt)
        session.commit()


def _load(digests: Sequence[str]) -> Dict[str, str]:
    with SessionLocal() as session:
        rows = (
            session.query(ToolMediaBlob.sha256, ToolMediaBlob.data)
            .filter(ToolMediaBlob.sha256.in_(list(digests)))
            .all()
        )
    return {digest: base64.b64encode(bytes(data)).decode("ascii") for digest, data in rows}


def _media_blocks(rows: Iterable[Any]) -> List[Mapping[str, Any]]:
    found: List[Mapping[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("content"), list):
            continue
        for block in row["content"]:
            if is_stored(block):
                found.append(block)
            elif (
                isinstance(block, Mapping)
                and block.get("type") == "tool_result"
                and isinstance(out := block.get("output"), list)
            ):
                found.extend(item for item in out if is_stored(item))
    return found


def hydrate_rows(rows: Sequence[Any]) -> List[Any]:
    """Resolve all stored media references across history rows in one batch DB query."""
    pending = _media_blocks(rows)
    if not pending:
        return list(rows)

    # Held here for this call: together the history's images may exceed the cache, which
    # then drops some of them before they are used below.
    digests = {str(block["source"].get("sha256") or "") for block in pending}
    media = {digest: data for digest in digests if (data := _cache_get(digest)) is not None}
    if missing := [digest for digest in digests if digest not in media]:
        try:
            loaded = _load(missing)
            media.update(loaded)
            for digest, data_b64 in loaded.items():
                _cache_put(digest, data_b64)
        except Exception as exc:  # noqa: BLE001
            logger.error("[tool-media] restore failed (%d refs): %s", len(missing), exc)

    def resolved(block: Mapping[str, Any]) -> Dict[str, Any]:
        digest = str(block["source"].get("sha256") or "")
        if (data_b64 := media.get(digest)) is None:
            logger.error("[tool-media] blob missing sha256=%s", digest[:12])
            return unavailable_note(block)
        return _data_block(
            block, {"type": "base64", "media_type": media_type_of(block), "data": data_b64}
        )

    hydrated: List[Any] = []
    for row in rows:
        blocks = row.get("content") if isinstance(row, Mapping) else None
        if not isinstance(blocks, list) or not _media_blocks([row]):
            hydrated.append(row)
            continue
        new_blocks = []
        for block in blocks:
            if is_stored(block):
                block = resolved(block)
            elif (
                isinstance(block, Mapping)
                and block.get("type") == "tool_result"
                and isinstance(out := block.get("output"), list)
            ):
                block = {
                    **block,
                    "output": [resolved(item) if is_stored(item) else item for item in out],
                }
            new_blocks.append(block)
        hydrated.append({**row, "content": new_blocks})
    return hydrated


def reset_cache() -> None:
    _cache.clear()
    process_state().cache_bytes = 0


@dataclass
class ToolMediaStoreState:
    cache_bytes: int = 0


_STATE = ToolMediaStoreState()


def process_state() -> ToolMediaStoreState:
    return _STATE

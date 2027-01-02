"""Which Milvus collection holds the memories, and moving them when the embedding model changes.

Vectors of different models cannot be compared, so another model (or width) needs every memory
embedded again. The new vectors go into a collection of their own; the stored pointer names the
new one only after everything was copied and counted. Until then, and after any failure, the
pointer and the old collection are untouched. The replaced collection is kept for a day.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterator, Optional

from core.foundation.db import engine as db_engine
from core.foundation.db.models import ContentBlock
from core.foundation.infra.time import as_utc, utc_now
from core.memory import llm
from core.memory.constants import MEMORY_COLLECTION_NAME
from sqlalchemy import text

logger = logging.getLogger(__name__)

# ``content_blocks`` row: {collection, model, dim, previous?, switched_at?}.
_POINTER_ID = "memory:vector_collection"
_READ_BATCH = 500
_WRITE_BATCH = 100
_EMBED_BATCH = 16
_EMBED_TIMEOUT_S = 60
# Longer than the model configuration takes to reach every process (core.models.config), with
# room for a write already under way.
_NOTICE_CHANGE_S = 10.0
_KEEP_PREVIOUS = timedelta(days=1)
_LOCK_KEY = int.from_bytes(
    hashlib.sha256(b"hugagent.memory.vector_rebuild").digest()[:8], "big", signed=True
)
_LOCAL_LOCK = threading.Lock()


class RebuildAbandoned(RuntimeError):
    """The configuration changed while the memories were being embedded for the previous one."""


def _wanted(cfg: dict) -> dict[str, Any]:
    return {
        "model": cfg["embedder"]["config"]["model"],
        "dim": int(cfg["vector_store"]["config"]["embedding_model_dims"]),
    }


def _read_pointer() -> dict[str, Any]:
    with db_engine.SessionLocal() as db:
        row = db.query(ContentBlock.payload).filter(ContentBlock.id == _POINTER_ID).first()
    return dict(row[0] or {}) if row else {}


def _write_pointer(payload: dict[str, Any]) -> None:
    with db_engine.SessionLocal() as db:
        db.merge(ContentBlock(id=_POINTER_ID, payload=payload))
        db.commit()


@contextmanager
def _only_one_process() -> Iterator[bool]:
    """Whether this caller may rebuild; the lock ends with the process, however it ends."""

    if not _LOCAL_LOCK.acquire(blocking=False):
        yield False
        return
    try:
        if db_engine.engine.dialect.name != "postgresql":
            yield True  # The desktop database has a single backend process.
            return
        with db_engine.engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            held = bool(
                connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": _LOCK_KEY})
            )
            try:
                yield held
            finally:
                if held:
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _LOCK_KEY})
    finally:
        _LOCAL_LOCK.release()


@contextmanager
def _milvus(cfg: dict) -> Iterator[Any]:
    from pymilvus import MilvusClient

    store = cfg["vector_store"]["config"]
    # pymilvus keeps one connection per address: closing this client closes every other one of the
    # process too. The caller therefore opens it only while no memory instance is published.
    client = MilvusClient(uri=store["url"], token=store.get("token") or "")
    try:
        yield client
    finally:
        client.close()


def _collection_width(client: Any, name: str) -> int:
    fields = client.describe_collection(name).get("fields", [])
    return next(
        (int(dim) for field in fields if (dim := (field.get("params") or {}).get("dim"))), 0
    )


def current_collection(cfg: dict) -> Optional[str]:
    """The collection serving the configured embedding model; None while one must be built first."""
    wanted = _wanted(cfg)
    pointer = _read_pointer()
    if pointer.get("collection") and {key: pointer.get(key) for key in wanted} == wanted:
        return str(pointer["collection"])
    if pointer.get("collection"):
        return None
    # Memories written before the pointer existed: which model made them was never recorded, so
    # vectors of the right width are taken to be the configured model's.
    with _milvus(cfg) as client:
        if client.has_collection(MEMORY_COLLECTION_NAME):
            width = _collection_width(client, MEMORY_COLLECTION_NAME)
            if width and width != wanted["dim"]:
                return None
    _write_pointer({**wanted, "collection": MEMORY_COLLECTION_NAME})
    return MEMORY_COLLECTION_NAME


def iterate_rows(client: Any, name: str, *, filter: str = "") -> Iterator[list[dict]]:
    """Every row's id and payload, in batches, however many there are."""
    iterator = client.query_iterator(
        name,
        batch_size=_READ_BATCH,
        filter=filter,
        output_fields=["id", "metadata"],
        consistency_level="Strong",
    )
    try:
        while batch := iterator.next():
            yield list(batch)
    finally:
        iterator.close()


def _digest(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


class _Embedder:
    def __init__(self, entry: dict) -> None:
        self._client = llm.openai_client(entry, timeout=_EMBED_TIMEOUT_S, max_retries=1)
        self._model = entry["model"]
        self._extra = {"dimensions": entry["embedding_dims"]} if entry.get("embedding_dims") else {}

    def _request(self, texts: list[str]) -> list[list[float]]:
        data = self._client.embeddings.create(input=texts, model=self._model, **self._extra).data
        return [item.embedding for item in sorted(data, key=lambda item: item.index or 0)]

    def __call__(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), _EMBED_BATCH):
            part = texts[start : start + _EMBED_BATCH]
            try:
                embedded = self._request(part)
            except Exception:
                if len(part) == 1:
                    raise
                embedded = [self._request([item])[0] for item in part]
            if len(embedded) != len(part):
                raise RuntimeError("embedding endpoint returned a different number of vectors")
            vectors.extend(embedded)
        return vectors

    def close(self) -> None:
        self._client.close()


def _copy_changes(
    client: Any, source: str, target: Any, embed: _Embedder, copied: dict[str, str]
) -> int:
    """Bring ``target`` up to date with ``source``; ``copied`` maps the ids it holds to their content."""
    changes = 0
    present: set[str] = set()
    pending: list[tuple[str, dict]] = []

    def flush() -> None:
        if not pending:
            return
        replaced = [row_id for row_id, _ in pending if row_id in copied]
        if replaced:
            target.client.delete(collection_name=target.collection_name, ids=replaced)
        target.insert(
            ids=[row_id for row_id, _ in pending],
            vectors=embed([payload["data"] for _, payload in pending]),
            payloads=[payload for _, payload in pending],
        )
        copied.update((row_id, _digest(payload)) for row_id, payload in pending)
        pending.clear()

    for batch in iterate_rows(client, source):
        for row in batch:
            payload = row.get("metadata") or {}
            if not payload.get("data"):
                continue  # Malformed legacy rows: there is no text to embed.
            row_id = str(row["id"])
            present.add(row_id)
            if copied.get(row_id) != _digest(payload):
                pending.append((row_id, payload))
                changes += 1
            if len(pending) >= _WRITE_BATCH:
                flush()
    flush()
    gone = [row_id for row_id in copied if row_id not in present]
    for start in range(0, len(gone), _WRITE_BATCH):
        target.client.delete(
            collection_name=target.collection_name, ids=gone[start : start + _WRITE_BATCH]
        )
    for row_id in gone:
        del copied[row_id]
    return changes + len(gone)


def _count(client: Any, name: str) -> int:
    rows = client.query(name, filter="", output_fields=["count(*)"], consistency_level="Strong")
    return int(rows[0]["count(*)"])


def rebuild(cfg: dict, *, still_wanted) -> bool:
    """Embed every memory with the configured model and switch to the result.

    False when another process is doing it. Raises when anything fails; the old collection then
    stays the current one. ``still_wanted()`` is asked right before switching.
    """
    from mem0.vector_stores.milvus import MilvusDB

    wanted = _wanted(cfg)
    with _only_one_process() as mine:
        if not mine:
            return False
        pointer = _read_pointer()
        if {key: pointer.get(key) for key in wanted} == wanted:
            return True  # Another process finished it in the meantime.
        source = str(pointer.get("collection") or MEMORY_COLLECTION_NAME)
        suffix = hashlib.sha256(json.dumps(wanted, sort_keys=True).encode()).hexdigest()[:12]
        name = f"{MEMORY_COLLECTION_NAME}_{suffix}"
        store = cfg["vector_store"]["config"]
        embed = _Embedder(cfg["embedder"]["config"])
        try:
            with _milvus(cfg) as client:
                if client.has_collection(name):
                    client.drop_collection(name)  # An unfinished copy, or one replaced earlier.
                target = MilvusDB(
                    url=store["url"],
                    token=store.get("token") or "",
                    collection_name=name,
                    embedding_model_dims=wanted["dim"],
                    metric_type=store["metric_type"],
                    db_name="",
                )
                try:
                    target.client.load_collection(name)
                    copied: dict[str, str] = {}
                    logger.warning(
                        "[MemoryService] embedding all memories of %s again for %s", source, wanted
                    )
                    if client.has_collection(source):
                        _copy_changes(client, source, target, embed, copied)
                        # Another process keeps writing to the old collection until it notices
                        # the new model; then nothing changes there any more.
                        time.sleep(_NOTICE_CHANGE_S)
                        while _copy_changes(client, source, target, embed, copied):
                            pass
                    stored = _count(target.client, name)
                    if stored != len(copied):
                        raise RuntimeError(
                            f"copied {len(copied)} memories but the new collection holds {stored}"
                        )
                    if not still_wanted():
                        raise RebuildAbandoned("the memory model changed again")
                    _write_pointer(
                        {
                            **wanted,
                            "collection": name,
                            "previous": source,
                            "switched_at": utc_now().isoformat(),
                        }
                    )
                except BaseException:
                    client.drop_collection(name)
                    raise
                logger.info("[MemoryService] %d memories now in %s", len(copied), name)
                retired = pointer.get("previous")
                if retired and retired not in (source, name) and client.has_collection(retired):
                    client.drop_collection(retired)
        finally:
            embed.close()
    return True


def drop_replaced_collection(client: Any) -> Optional[str]:
    """Remove the collection the last switch replaced once the new one has served for a day."""
    pointer = _read_pointer()
    previous, switched_at = pointer.get("previous"), pointer.get("switched_at")
    if not previous or not switched_at or previous == pointer.get("collection"):
        return None
    if as_utc(datetime.fromisoformat(switched_at)) > utc_now() - _KEEP_PREVIOUS:
        return None
    if client.has_collection(previous):
        client.drop_collection(previous)
    _write_pointer(
        {key: value for key, value in pointer.items() if key not in ("previous", "switched_at")}
    )
    return str(previous)

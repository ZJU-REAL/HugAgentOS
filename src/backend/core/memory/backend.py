"""Memory backend configuration, singleton lifecycle and vector reconciliation."""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, field
from typing import Optional

from core.config.settings import settings
from core.memory.constants import MEMORY_COLLECTION_NAME

logger = logging.getLogger(__name__)

_MIGRATION_MAX_ROWS = 10_000
os.environ.setdefault("MEM0_TELEMETRY", "false")


def _make_openai_client(entry: dict, *, timeout: Optional[float] = None, max_retries: int = 0):
    from core.harness.registry.model_credentials import sync_client_kwargs
    from openai import OpenAI

    kw = sync_client_kwargs(entry["api_key"], entry["openai_base_url"], **({"timeout": timeout} if timeout is not None else {}))
    if timeout is not None:
        kw["timeout"] = timeout
    return OpenAI(api_key=entry["api_key"], base_url=entry["openai_base_url"], max_retries=max_retries, **kw)


def _build_mem0_config() -> dict:
    """Assemble mem0 config from DB role configs with env fallbacks."""
    try:
        from core.models.config import ModelConfigService

        mem_cfg = ModelConfigService.get_instance().resolve("memory")
    except Exception:
        mem_cfg = None


    # Endpoint, vector width and whether to send ``dimensions`` all come from the
    # embedding facts settled when the model was saved; mem0 passes ``dimensions``
    # only when ``embedding_dims`` is set, which we do only when the endpoint honours it.
    from core.models.embedding_facts import active_embedding

    embed = active_embedding()
    embed_dims = embed.spec.dim

    config: dict = {
        "llm": {
            "provider": "openai",
            "config": {
                "model": mem_cfg.model_name if mem_cfg else settings.memory.model_name,
                "openai_base_url": mem_cfg.base_url if mem_cfg else settings.memory.model_url,
                "api_key": mem_cfg.api_key if mem_cfg else settings.memory.api_key,
                "temperature": 0.1,
                "max_tokens": 2000,
            },
        },
        "embedder": {
            "provider": "openai",
            "config": {
                "model": embed.model_name,
                "openai_base_url": embed.base_url,
                "api_key": embed.api_key,
                "embedding_dims": embed.spec.request_dimensions,
            },
        },
        "vector_store": {
            "provider": "milvus",
            "config": {
                "url": settings.memory.milvus_url,
                "token": settings.memory.milvus_token,
                "collection_name": MEMORY_COLLECTION_NAME,
                "embedding_model_dims": embed_dims,
                "metric_type": "COSINE",
            },
        },
        "version": "v1.1",
    }

    provider = settings.memory.vector_provider
    if provider == "pgvector":
        from core.db.engine import DATABASE_URL
        from core.memory.pgvector_store import vector_config

        config["vector_store"] = vector_config(DATABASE_URL, embed_dims)
        config["history_db_path"] = ":memory:"
    elif provider != "milvus":
        raise ValueError("MEM0_VECTOR_PROVIDER must be milvus or pgvector")
    return config


def _reconcile_vector_collection(cfg: dict) -> Optional[list]:
    """Reconcile an existing Milvus collection whose dim no longer matches."""
    if cfg["vector_store"]["provider"] == "pgvector":
        return None
    vs = cfg["vector_store"]["config"]
    client = None
    try:
        from pymilvus import MilvusClient

        client = MilvusClient(uri=vs["url"], token=vs.get("token") or "")
        name = vs["collection_name"]
        if not client.has_collection(name):
            return None
        existing = next(
            (int(dim) for f in client.describe_collection(name).get("fields", []) if (dim := (f.get("params") or {}).get("dim"))),
            0,
        )
        desired = int(vs["embedding_model_dims"])
        if not existing or existing == desired:
            return None
        rows = int(client.get_collection_stats(name).get("row_count", 0) or 0)
        if rows == 0:
            client.drop_collection(name)
            logger.warning("[MemoryService] empty collection %s at %d dims != target %d — dropped for rebuild", name, existing, desired)
            return None
        if rows > _MIGRATION_MAX_ROWS:
            logger.error("[MemoryService] collection %s holds %d rows at %d dims != target %d — too large for automatic migration, migrate it manually", name, rows, existing, desired)
            return None
        replay = _reembed_rows(client, name, cfg)
        if replay is None:
            logger.error("[MemoryService] collection %s needs migration from %d to %d dims but re-embedding failed — keeping the old collection", name, existing, desired)
            return None
        client.drop_collection(name)
        logger.warning("[MemoryService] migrating collection %s: %d memories re-embedded from %d to %d dims", name, len(replay), existing, desired)
        return replay
    except Exception as exc:
        logger.warning("[MemoryService] collection reconcile failed (ignored): %s", exc)
        return None
    finally:
        if client is not None:
            try:
                client.close()
            except Exception as fallback_error:
                from core.infra.failures import record_best_effort_failure
                record_best_effort_failure("core.memory.backend:_reconcile_vector_collection", fallback_error)


def _reembed_rows(client, name: str, cfg: dict) -> Optional[list]:
    """Fetch every stored payload and embed its text with the new embedder before dropping."""
    emb = cfg["embedder"]["config"]
    try:
        oai = _make_openai_client(emb, timeout=30, max_retries=1)
        out, offset, page = [], 0, 500
        while True:
            batch = client.query(
                collection_name=name, filter='id != ""', output_fields=["id", "metadata"],
                offset=offset, limit=page,
            )
            if not batch:
                break
            for row in batch:
                payload = row.get("metadata") or {}
                text = payload.get("data")
                if not text:
                    continue  # e.g. malformed legacy rows; nothing to re-embed
                extra = {"dimensions": emb["embedding_dims"]} if emb.get("embedding_dims") else {}
                vector = oai.embeddings.create(input=[text], model=emb["model"], **extra).data[0].embedding
                out.append({"id": row.get("id"), "payload": payload, "vector": vector})
            if len(batch) < page:
                break
            offset += page
        return out
    except Exception as exc:
        logger.error("[MemoryService] re-embedding for migration failed: %s", exc)
        return None


def _replay_migrated_rows(instance, rows: list) -> None:
    """Insert re-embedded rows into the collection mem0 just recreated."""
    try:
        instance.vector_store.insert(
            ids=[r["id"] for r in rows], vectors=[r["vector"] for r in rows], payloads=[r["payload"] for r in rows],
        )
        logger.info("[MemoryService] migration replay done: %d memories restored", len(rows))
    except Exception as exc:
        logger.error("[MemoryService] migration replay failed (%d rows): %s", len(rows), exc)


def _desktop_memory_epoch() -> str:
    """Nonsecret identity for clients that hold desktop authorization hooks."""
    from core.harness.registry.host_runtime import requires_remote_execution as bridge_enabled
    from core.harness.registry.run_capabilities import has_run_capabilities

    if not bridge_enabled() or not has_run_capabilities():
        return ""
    from core.harness.registry.execution_identity import get_state, state_fingerprint as _state_fingerprint

    return _state_fingerprint(get_state())


def _close_failed_memory(instance) -> None:
    """Close clients owned by an unpublished mem0 instance, preserving stored data."""
    from core.memory.pgvector_store import close_vector_store

    closers = [
        lambda: close_vector_store(instance.vector_store),
        instance.embedding_model.client.close,
        instance.llm.client.close,
        instance.close,
    ]
    telemetry = getattr(instance, "_telemetry_vector_store", None)
    if telemetry is not None:
        closers.append(lambda: close_vector_store(telemetry))
    for close in closers:
        try:
            close()
        except Exception as exc:
            logger.warning("[MemoryService] cleanup error_type=%s", type(exc).__name__)


def _check_epoch(epoch: str) -> None:
    if epoch != _desktop_memory_epoch():
        from core.harness.capability_errors import CloudUnavailable

        raise CloudUnavailable("cloud account changed while preparing memory")


def _get_memory() -> Optional[object]:
    """Thread-safe lazy initialization; caches on success and allows retry on failure."""
    if not settings.memory.enabled:
        return None
    state = process_state()
    epoch = _desktop_memory_epoch()
    if state.memory_instance is not None and state.memory_epoch == epoch:
        return state.memory_instance

    with state.memory_lock:
        epoch = _desktop_memory_epoch()
        if state.memory_instance is not None and state.memory_epoch == epoch:
            return state.memory_instance
        state.memory_instance = None
        state.memory_epoch = None
        instance = None
        try:
            from mem0 import Memory

            cfg = _build_mem0_config()
            replay_rows = _reconcile_vector_collection(cfg)
            logger.info("[MemoryService] 初始化 mem0.Memory (graph=%s)", settings.memory.graph_enabled)
            instance = Memory.from_config(cfg)
            if cfg["vector_store"]["provider"] == "pgvector":
                from core.memory.pgvector_store import prepare_collection

                prepare_collection(instance.vector_store)
            else:
                instance.vector_store.client.load_collection(collection_name=MEMORY_COLLECTION_NAME)
            from core.harness.registry.model_credentials import is_reference

            for component, section in ((instance.llm, "llm"), (instance.embedding_model, "embedder")):
                entry = cfg[section]["config"]
                if is_reference(entry["api_key"]):
                    old_client = component.client
                    component.client = _make_openai_client(entry, max_retries=0)
                    old_client.close()
            _check_epoch(epoch)
            if replay_rows:
                _replay_migrated_rows(instance, replay_rows)
            _check_epoch(epoch)
            state.memory_instance = instance
            state.memory_epoch = epoch
            state.memory_init_failed = False
            return state.memory_instance
        except Exception as exc:
            if instance is not None:
                _close_failed_memory(instance)
            state.memory_init_failed = True
            logger.error("[MemoryService] 初始化失败，记忆功能将降级为空: %s", exc)
            return None


def _reset_memory() -> None:
    """Reset the cached memory instance so the next ``_get_memory()`` reinitializes it."""
    state = process_state()
    with state.memory_lock:
        state.memory_instance = None
        state.memory_epoch = None
        state.memory_init_failed = False
    logger.info("[MemoryService] 已重置 mem0 实例，下次调用将重新初始化")


def reset_runtime() -> None:
    """Invalidation entry point for model-config changes."""
    _reset_memory()


def _is_connection_error(exc: Exception) -> bool:
    """Check if an exception indicates a broken Milvus/gRPC connection."""
    msg = str(exc).lower()
    return any(kw in msg for kw in ("closed channel", "connection refused", "unavailable", "grpc"))


def _is_auth_error(exc: Exception) -> bool:
    """Check if an exception indicates stale/invalid model credentials."""
    msg = str(exc).lower()
    return any(
        kw in msg
        for kw in ("invalid_api_key", "incorrect api key", "unauthorized", "error code: 401", "401 unauthorized")
    )


@dataclass
class BackendState:
    memory_instance: object = None
    memory_epoch: Optional[str] = None
    memory_lock: object = field(default_factory=lambda: threading.Lock())
    memory_init_failed: object = False


_STATE = BackendState()


def process_state() -> BackendState:
    return _STATE

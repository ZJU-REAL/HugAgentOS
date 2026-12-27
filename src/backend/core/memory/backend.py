"""Memory backend configuration, singleton lifecycle and vector reconciliation."""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from core.config.settings import settings
from core.infra.hashing import stable_json_hash
from core.memory.constants import MEMORY_COLLECTION_NAME

logger = logging.getLogger(__name__)

# While another process embeds the memories again, and after an attempt that failed.
_REBUILD_POLL_S = 5.0
_REBUILD_RETRY_S = 60.0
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


def _config_version() -> int:
    """Moves whenever any model configuration changed, in this or another process."""
    try:
        from core.models.config import ModelConfigService

        return ModelConfigService.get_instance().version
    except Exception:  # The configuration itself falls back to the environment, see above.
        return 0


def _fingerprint(cfg: dict) -> str:
    return stable_json_hash(cfg)


def _current_instance(epoch: str, version: int):
    state = process_state()
    if state.memory_instance is not None and state.memory_epoch == epoch and state.config_version == version:
        return state.memory_instance
    return None


def vectors_unavailable() -> bool:
    """The memories are being embedded again, here or in another process: wait, do not fail."""
    return time.monotonic() < process_state().rebuild_retry_at


def _rebuild_in_background(cfg: dict, fingerprint: str) -> None:
    """Off the request path: embedding thousands of memories takes minutes."""
    state = process_state()

    def still_wanted() -> bool:
        return _fingerprint(_build_mem0_config()) == fingerprint

    def run() -> None:
        from core.memory.vector_rebuild import rebuild

        retry_in = _REBUILD_POLL_S
        try:
            if rebuild(cfg, still_wanted=still_wanted):
                retry_in = 0.0
        except Exception as exc:
            retry_in = _REBUILD_RETRY_S
            logger.error("[MemoryService] embedding the memories again failed, the stored ones are kept: %s", exc)
        finally:
            state.rebuild_retry_at = time.monotonic() + retry_in

    state.rebuild_retry_at = float("inf")
    threading.Thread(target=run, name="memory-vector-rebuild", daemon=True).start()


def _get_memory() -> Optional[object]:
    """Thread-safe lazy initialization; caches on success and allows retry on failure."""
    if not settings.memory.enabled:
        return None
    state = process_state()
    epoch, version = _desktop_memory_epoch(), _config_version()
    if (instance := _current_instance(epoch, version)) is not None:
        return instance
    if vectors_unavailable():
        return None

    with state.memory_lock:
        epoch, version = _desktop_memory_epoch(), _config_version()
        if (instance := _current_instance(epoch, version)) is not None:
            return instance
        if vectors_unavailable():
            return None
        instance = None
        try:
            from mem0 import Memory

            cfg = _build_mem0_config()
            fingerprint = _fingerprint(cfg)
            if (
                state.memory_instance is not None
                and state.memory_epoch == epoch
                and state.config_fingerprint == fingerprint
            ):
                state.config_version = version  # Some other model changed.
                return state.memory_instance
            state.memory_instance = None
            state.memory_epoch = None
            if cfg["vector_store"]["provider"] != "pgvector":
                collection = _vector_collection(cfg)
                if collection is None:
                    _rebuild_in_background(cfg, fingerprint)
                    return None
                cfg = {**cfg, "vector_store": {
                    **cfg["vector_store"],
                    "config": {**cfg["vector_store"].get("config", {}), "collection_name": collection},
                }}
            logger.info("[MemoryService] 初始化 mem0.Memory (graph=%s)", settings.memory.graph_enabled)
            instance = Memory.from_config(cfg)
            if cfg["vector_store"]["provider"] == "pgvector":
                from core.memory.pgvector_store import prepare_collection

                prepare_collection(instance.vector_store)
            else:
                instance.vector_store.client.load_collection(collection_name=collection)
            from core.harness.registry.model_credentials import is_reference

            for component, section in ((instance.llm, "llm"), (instance.embedding_model, "embedder")):
                entry = cfg[section]["config"]
                if is_reference(entry["api_key"]):
                    old_client = component.client
                    component.client = _make_openai_client(entry, max_retries=0)
                    old_client.close()
            _check_epoch(epoch)
            state.memory_instance = instance
            state.memory_epoch = epoch
            state.config_version = version
            state.config_fingerprint = fingerprint
            state.memory_init_failed = False
            return state.memory_instance
        except Exception as exc:
            if instance is not None:
                _close_failed_memory(instance)
            state.memory_init_failed = True
            logger.error("[MemoryService] 初始化失败，记忆功能将降级为空: %s", exc)
            return None


def _vector_collection(cfg: dict) -> Optional[str]:
    from core.memory.vector_rebuild import current_collection

    return current_collection(cfg)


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
    # What the instance was built from: the configuration version it was last checked against,
    # and a digest of the configuration itself.
    config_version: int = -1
    config_fingerprint: str = ""
    # Monotonic time before which nobody asks again whether the vectors are ready.
    rebuild_retry_at: float = 0.0


_STATE = BackendState()


def process_state() -> BackendState:
    return _STATE

"""Memory backend configuration, singleton lifecycle and vector reconciliation."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional, TypeVar

from core.foundation.config.settings import settings
from core.foundation.db import engine as db_engine
from core.foundation.harness.capability_errors import CloudUnavailable
from core.foundation.harness.registry.host_identity import get_state, state_fingerprint
from core.foundation.harness.registry.host_runtime import requires_remote_execution
from core.foundation.harness.registry.model_credentials import is_reference
from core.foundation.harness.registry.run_capabilities import has_run_capabilities
from core.foundation.infra.hashing import stable_json_hash
from core.memory import llm
from core.memory.constants import MEMORY_COLLECTION_NAME
from core.memory.vector import pgvector, rebuild
from core.models.config import ModelConfigService
from core.models.retrieval import embedding_facts

logger = logging.getLogger(__name__)

T = TypeVar("T")

# While another process embeds the memories again, and after an attempt that failed.
_REBUILD_POLL_S = 5.0
_REBUILD_RETRY_S = 60.0
os.environ.setdefault("MEM0_TELEMETRY", "false")


def _build_mem0_config() -> dict:
    """Assemble mem0 config from DB role configs with env fallbacks."""
    try:
        mem_cfg = ModelConfigService.get_instance().resolve("memory")
    except Exception:
        mem_cfg = None

    # Endpoint, vector width and whether to send ``dimensions`` all come from the
    # embedding facts settled when the model was saved; mem0 passes ``dimensions``
    # only when ``embedding_dims`` is set, which we do only when the endpoint honours it.

    embed = embedding_facts.active_embedding()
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
        config["vector_store"] = pgvector.vector_config(db_engine.DATABASE_URL, embed_dims)
        config["history_db_path"] = ":memory:"
    elif provider != "milvus":
        raise ValueError("MEM0_VECTOR_PROVIDER must be milvus or pgvector")
    return config


def _desktop_memory_epoch() -> str:
    """Nonsecret identity for clients that hold desktop authorization hooks."""

    if not requires_remote_execution() or not has_run_capabilities():
        return ""

    return state_fingerprint(get_state())


def _close_failed_memory(instance) -> None:
    """Close clients owned by an unpublished mem0 instance, preserving stored data."""
    closers = [
        lambda: pgvector.close_vector_store(instance.vector_store),
        instance.embedding_model.client.close,
        instance.llm.client.close,
        instance.close,
    ]
    telemetry = getattr(instance, "_telemetry_vector_store", None)
    if telemetry is not None:
        closers.append(lambda: pgvector.close_vector_store(telemetry))
    for close in closers:
        try:
            close()
        except Exception as exc:
            logger.warning("[MemoryService] cleanup error_type=%s", type(exc).__name__)


def _check_epoch(epoch: str) -> None:
    if epoch != _desktop_memory_epoch():
        raise CloudUnavailable("cloud account changed while preparing memory")


def _config_version() -> int:
    """Moves whenever any model configuration changed, in this or another process."""
    try:
        return ModelConfigService.get_instance().version
    except Exception:  # The configuration itself falls back to the environment, see above.
        return 0


def _current_instance(epoch: str, version: int):
    state = process_state()
    if (
        state.memory_instance is not None
        and state.memory_epoch == epoch
        and state.config_version == version
    ):
        return state.memory_instance
    return None


def vectors_unavailable() -> bool:
    """The memories are being embedded again, here or in another process: wait, do not fail."""
    return time.monotonic() < process_state().rebuild_retry_at


def _rebuild_in_background(cfg: dict, fingerprint: str) -> None:
    """Off the request path: embedding thousands of memories takes minutes."""
    state = process_state()

    def still_wanted() -> bool:
        return stable_json_hash(_build_mem0_config()) == fingerprint

    def run() -> None:
        retry_in = _REBUILD_POLL_S
        try:
            if rebuild.rebuild(cfg, still_wanted=still_wanted):
                retry_in = 0.0
        except Exception as exc:
            retry_in = _REBUILD_RETRY_S
            logger.error(
                "[MemoryService] embedding the memories again failed, the stored ones are kept: %s",
                exc,
            )
        finally:
            state.rebuild_retry_at = time.monotonic() + retry_in

    state.rebuild_retry_at = float("inf")
    threading.Thread(target=run, name="memory-vector-rebuild", daemon=True).start()


def get_memory() -> Optional[object]:
    """Thread-safe lazy initialization; caches on success and allows retry on failure."""
    if not settings.memory.enabled:
        return None
    state = process_state()
    if (instance := _current_instance(_desktop_memory_epoch(), _config_version())) is not None:
        return instance
    if vectors_unavailable():
        return None

    with state.memory_lock:
        epoch, version = _desktop_memory_epoch(), _config_version()
        if (instance := _current_instance(epoch, version)) is not None:
            return instance
        if vectors_unavailable():
            return None
        try:
            return _initialize(epoch, version)
        except Exception as exc:
            state.memory_init_failed = True
            logger.error("[MemoryService] 初始化失败，记忆功能将降级为空: %s", exc)
            return None


def _initialize(epoch: str, version: int) -> Optional[object]:
    """Build and publish the instance for the current configuration. Caller holds the lock."""
    state = process_state()
    cfg = _build_mem0_config()
    fingerprint = stable_json_hash(cfg)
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
        collection = rebuild.current_collection(cfg)
        if collection is None:
            _rebuild_in_background(cfg, fingerprint)
            return None
        store = cfg["vector_store"]
        store["config"] = {**store.get("config", {}), "collection_name": collection}
    instance = _open_instance(cfg, epoch)
    state.memory_instance = instance
    state.memory_epoch = epoch
    state.config_version = version
    state.config_fingerprint = fingerprint
    state.memory_init_failed = False
    return instance


def _open_instance(cfg: dict, epoch: str) -> object:
    """A ready mem0 instance; whatever it opened is closed again when a step fails."""
    from mem0 import Memory

    logger.info("[MemoryService] 初始化 mem0.Memory (graph=%s)", settings.memory.graph_enabled)
    instance = Memory.from_config(cfg)
    try:
        store = cfg["vector_store"]
        if store["provider"] == "pgvector":
            pgvector.prepare_collection(instance.vector_store)
        else:
            instance.vector_store.client.load_collection(
                collection_name=store["config"]["collection_name"]
            )
        for component, section in ((instance.llm, "llm"), (instance.embedding_model, "embedder")):
            entry = cfg[section]["config"]
            if is_reference(entry["api_key"]):
                old_client = component.client
                component.client = llm.openai_client(entry, max_retries=0)
                old_client.close()
        _check_epoch(epoch)
    except Exception:
        _close_failed_memory(instance)
        raise
    return instance


def reset_runtime() -> None:
    """Drop the cached instance, so the next :func:`get_memory` builds one from the current
    model configuration."""
    state = process_state()
    with state.memory_lock:
        state.memory_instance = None
        state.memory_epoch = None
        state.memory_init_failed = False
    logger.info("[MemoryService] 已重置 mem0 实例，下次调用将重新初始化")


class StoreUnavailable(RuntimeError):
    """No instance to call; ``cause`` is the error that made the previous one be dropped, if any."""

    def __init__(self, cause: Optional[Exception] = None) -> None:
        super().__init__("memory store unavailable")
        self.cause = cause


async def call_store(
    op: Callable[[Any], T], *, run: Callable[..., Awaitable[T]] = asyncio.to_thread
) -> T:
    """``op(memory)`` in a worker thread, once more on a fresh instance when this one looks stale.

    ``run`` is how the thread is awaited: ``run_effect`` for writes, which must not be abandoned.
    """
    stale: Optional[Exception] = None
    while True:
        # The first call builds the store clients over the network.
        memory = await asyncio.to_thread(get_memory)
        if memory is None:
            raise StoreUnavailable(stale)
        try:
            return await run(op, memory)
        except Exception as exc:
            if stale is not None or not (is_connection_error(exc) or is_auth_error(exc)):
                raise
            logger.warning("[MemoryService] Milvus 连接断开，正在重置并重试: %s", exc)
            stale = exc
            reset_runtime()


def is_connection_error(exc: Exception) -> bool:
    """Check if an exception indicates a broken Milvus/gRPC connection."""
    msg = str(exc).lower()
    return any(kw in msg for kw in ("closed channel", "connection refused", "unavailable", "grpc"))


def is_auth_error(exc: Exception) -> bool:
    """Check if an exception indicates stale/invalid model credentials."""
    msg = str(exc).lower()
    return any(
        kw in msg
        for kw in (
            "invalid_api_key",
            "incorrect api key",
            "unauthorized",
            "error code: 401",
            "401 unauthorized",
        )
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

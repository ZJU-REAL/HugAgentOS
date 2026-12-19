"""Embedding endpoint facts, settled once per model and stored in ``extra_config``.

Two facts decide how every embedding request is shaped and how wide every vector
collection is:

- the model's native output width (one probe call, measure the vector length);
- whether the endpoint honours the OpenAI ``dimensions`` parameter (matryoshka
  truncation). qwen3-style endpoints reject the parameter outright; others
  silently ignore it. Either way the answer is "no" and the parameter is omitted.

Both are probed when the model is saved (``autofill_embedding_facts``), at startup
for rows saved before this existed (``backfill_missing_embedding_facts``), and — as a
last resort when both of those could not reach the endpoint — once on first use,
persisted, so the request path afterwards only reads them. A probe that cannot reach
a conclusion writes nothing; there is no default width to fall back to.

The facts are keyed by ``(base_url, model_name, target dimension)``: changing any of
them makes the stored facts stale and they are probed again. The target dimension is
the operator's optional ``extra_config.dimensions`` (``MEM0_EMBED_DIMS`` for an
env-configured endpoint). It is sent only when the endpoint is known to honour it;
otherwise vectors keep the native width and that width is what collections use.

All reading and writing of these keys happens in this module.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from core.models.constants import DIM_PROBE_RETRY_SECONDS

logger = logging.getLogger(__name__)

_TARGET_KEY = "dimensions"
_NATIVE_DIM_KEY = "embedding_native_dim"
_ACCEPTS_KEY = "embedding_accepts_dimensions"
_PROBED_FOR_KEY = "embedding_probed_for"
_PROBE_TEXT = "dimension probe"
# Status codes with which an endpoint rejects a request body it does not accept.
_REJECTED_STATUS = frozenset({400, 422})


class EmbeddingFactsUnavailable(RuntimeError):
    """The embedding endpoint's facts are unknown and could not be probed right now."""


@dataclass(frozen=True)
class EmbeddingFacts:
    native_dim: int
    accepts_dimensions: bool


@dataclass(frozen=True)
class EmbeddingSpec:
    """What the runtime needs: the vector width and the ``dimensions`` value to send."""

    dim: int
    request_dimensions: Optional[int] = None


@dataclass(frozen=True)
class ActiveEmbedding:
    base_url: str
    model_name: str
    api_key: str
    spec: EmbeddingSpec


@dataclass
class _ProcessState:
    # Facts for endpoints with no database row (env configuration), or settled in this
    # process before the row write became visible. Keyed by fingerprint.
    facts: dict[str, EmbeddingFacts] = field(default_factory=dict)
    failed_at: dict[str, float] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


_STATE = _ProcessState()


def process_state() -> _ProcessState:
    return _STATE


# ── Pure helpers (no IO) ─────────────────────────────────────────────


def target_dimension(extra: Optional[dict]) -> Optional[int]:
    """The operator's requested output width, or None when not configured."""
    raw = (extra or {}).get(_TARGET_KEY)
    try:
        value = int(raw) if raw not in (None, "") else 0
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _fingerprint(base_url: str, model_name: str, target: Optional[int]) -> str:
    return f"{(base_url or '').strip().rstrip('/')}|{model_name or ''}|{target or ''}"


def stored_facts(extra: Optional[dict], base_url: str, model_name: str) -> Optional[EmbeddingFacts]:
    """Facts recorded for exactly this endpoint/model/target, or None when missing or stale."""
    extra = extra or {}
    if extra.get(_PROBED_FOR_KEY) != _fingerprint(base_url, model_name, target_dimension(extra)):
        return None
    native = extra.get(_NATIVE_DIM_KEY)
    accepts = extra.get(_ACCEPTS_KEY)
    if not isinstance(native, int) or native <= 0 or not isinstance(accepts, bool):
        return None
    return EmbeddingFacts(native_dim=native, accepts_dimensions=accepts)


def record_facts(extra: dict, base_url: str, model_name: str, facts: EmbeddingFacts) -> None:
    """Write ``facts`` into ``extra`` (in place) for the current endpoint/model/target."""
    extra[_NATIVE_DIM_KEY] = facts.native_dim
    extra[_ACCEPTS_KEY] = facts.accepts_dimensions
    extra[_PROBED_FOR_KEY] = _fingerprint(base_url, model_name, target_dimension(extra))


def spec_for(facts: EmbeddingFacts, target: Optional[int]) -> EmbeddingSpec:
    """Send ``dimensions`` only when a target is configured and the endpoint honours it."""
    if target and facts.accepts_dimensions and target != facts.native_dim:
        return EmbeddingSpec(dim=target, request_dimensions=target)
    return EmbeddingSpec(dim=facts.native_dim)


def stored_spec(extra: Optional[dict], base_url: str, model_name: str) -> Optional[EmbeddingSpec]:
    """Spec from recorded facts only; never probes. None when the facts are not settled."""
    facts = stored_facts(extra, base_url, model_name)
    return spec_for(facts, target_dimension(extra)) if facts else None


# ── Probe (blocking; async callers go through asyncio.to_thread) ─────


def _post(base_url: str, api_key: str, model_name: str, extra_body: dict, timeout: float):
    from core.models.service_endpoint import endpoint_headers, http_session

    base = base_url.strip().rstrip("/")
    return http_session().post(
        f"{base}/embeddings",
        headers=endpoint_headers(api_key, base),
        json={"input": [_PROBE_TEXT], "model": model_name, **extra_body},
        timeout=timeout,
    )


def _vector_length(resp) -> Optional[int]:
    try:
        vector = resp.json()["data"][0]["embedding"]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    return len(vector) if isinstance(vector, list) and vector else None


def probe_embedding_facts(
    base_url: str, api_key: str, model_name: str, target: Optional[int]
) -> Optional[EmbeddingFacts]:
    """Two small requests: native width, then whether ``dimensions`` is honoured.

    The second request asks for the configured target (or half the native width when
    none is configured) and counts as support only when the reply has exactly that
    width — an endpoint that accepts the field but ignores it does not support it.
    Returns None when either answer is inconclusive (network, auth, 5xx, odd body).
    """
    from core.config.settings import settings

    if not base_url or not model_name:
        return None
    timeout = settings.kb.embed_timeout_seconds
    try:
        first = _post(base_url, api_key, model_name, {}, timeout)
        if not first.ok:
            logger.info("[embedding] facts probe for %s: HTTP %s", model_name, first.status_code)
            return None
        native = _vector_length(first)
        if not native:
            logger.info("[embedding] facts probe for %s: no vector in reply", model_name)
            return None
        asked = target if target and target != native else native // 2
        if asked < 1:
            return EmbeddingFacts(native_dim=native, accepts_dimensions=False)
        second = _post(base_url, api_key, model_name, {"dimensions": asked}, timeout)
    except Exception as exc:
        logger.info("[embedding] facts probe for %s failed: %s", model_name, exc)
        return None
    if second.ok:
        return EmbeddingFacts(native_dim=native, accepts_dimensions=_vector_length(second) == asked)
    if second.status_code in _REJECTED_STATUS:
        return EmbeddingFacts(native_dim=native, accepts_dimensions=False)
    logger.info(
        "[embedding] dimensions probe for %s inconclusive: HTTP %s", model_name, second.status_code
    )
    return None


def _log_settled(model_name: str, facts: EmbeddingFacts, target: Optional[int], how: str) -> None:
    spec = spec_for(facts, target)
    logger.info(
        "[embedding] %s facts for %s: native_dim=%d accepts_dimensions=%s -> vectors %d wide%s",
        how,
        model_name,
        facts.native_dim,
        facts.accepts_dimensions,
        spec.dim,
        " (sending dimensions)" if spec.request_dimensions else "",
    )
    if target and target != spec.dim:
        logger.warning(
            "[embedding] %s: configured dimensions=%d is not honoured by the endpoint; "
            "vectors keep the native width %d",
            model_name,
            target,
            facts.native_dim,
        )


# ── Save time ────────────────────────────────────────────────────────


async def autofill_embedding_facts(
    provider_type: str,
    base_url: str,
    api_key: str,
    model_name: str,
    extra_config: Optional[dict],
) -> None:
    """Settle the facts in place when a model is saved; no-op for non-embedding models.

    Facts that still match the endpoint/model/target are kept without a new probe.
    An inconclusive probe writes nothing (startup or first use retries).
    """
    if provider_type != "embedding" or not isinstance(extra_config, dict):
        return
    if stored_facts(extra_config, base_url, model_name) is not None:
        return
    for key in (_NATIVE_DIM_KEY, _ACCEPTS_KEY, _PROBED_FOR_KEY):
        extra_config.pop(key, None)
    target = target_dimension(extra_config)
    facts = await asyncio.to_thread(probe_embedding_facts, base_url, api_key, model_name, target)
    if facts is None:
        logger.info("[embedding] facts for %s not settled on save; will retry later", model_name)
        return
    record_facts(extra_config, base_url, model_name, facts)
    _log_settled(model_name, facts, target, "settled on save")


# ── Startup backfill ─────────────────────────────────────────────────


def _pending(db, provider_id: Optional[str] = None) -> list[tuple[str, str, str, str, dict]]:
    from core.models.repository import list_providers

    return [
        (p.provider_id, p.model_name, p.base_url, p.api_key, dict(p.extra_config or {}))
        for p in list_providers(db)
        if p.provider_type == "embedding"
        and (p.is_active if provider_id is None else p.provider_id == provider_id)
        and stored_facts(p.extra_config, p.base_url, p.model_name) is None
    ]


def _persist(
    db, provider_id: str, base_url: str, model_name: str, target: Optional[int], facts: EmbeddingFacts
) -> bool:
    """Record ``facts`` on the row unless its endpoint/model/target changed meanwhile."""
    from core.models.repository import get_provider, update_provider

    row = get_provider(db, provider_id)
    if row is None:
        return False
    extra = dict(row.extra_config or {})
    current = _fingerprint(row.base_url, row.model_name, target_dimension(extra))
    if current != _fingerprint(base_url, model_name, target):
        logger.info("[embedding] %s changed while probing; facts not recorded", model_name)
        return False
    if stored_facts(extra, row.base_url, row.model_name) == facts:
        return False
    record_facts(extra, row.base_url, row.model_name, facts)
    update_provider(db, provider_id, extra_config=extra)
    return True


def _persist_all(db, updates) -> int:
    return sum(_persist(db, *update) for update in updates)


async def _settle_rows(pending, how: str) -> int:
    from core.db.threads import run_in_session

    if not pending:
        return 0
    results = await asyncio.gather(
        *(
            asyncio.to_thread(probe_embedding_facts, base_url, api_key, model, target_dimension(extra))
            for _, model, base_url, api_key, extra in pending
        ),
        return_exceptions=True,
    )
    updates = []
    for (provider_id, model, base_url, _, extra), facts in zip(pending, results):
        if not isinstance(facts, EmbeddingFacts):
            logger.warning(
                "[embedding] %s: facts for %s could not be probed; first use will retry", how, model
            )
            continue
        _log_settled(model, facts, target_dimension(extra), how)
        updates.append((provider_id, base_url, model, target_dimension(extra), facts))
    if not updates:
        return 0
    return await run_in_session(_persist_all, updates)


async def backfill_missing_embedding_facts() -> int:
    """Probe every active embedding row without current facts; idempotent. Returns rows written."""
    from core.db.threads import run_in_session

    return await _settle_rows(await run_in_session(_pending), "startup backfill")


async def settle_saved_embedding_facts(provider_id: str) -> int:
    """Settle one saved row after a successful connection test, if its facts are missing/stale."""
    from core.db.threads import run_in_session

    pending = await run_in_session(_pending, provider_id)
    return await _settle_rows(pending, "settled on test")


# ── Runtime ──────────────────────────────────────────────────────────


def _resolve() -> tuple[str, str, str, dict, str]:
    """``(base_url, model_name, api_key, extra, provider_id)`` of the embedding role.

    Falls back to the ``MEM0_EMBED_*`` environment when no row is assigned; that
    configuration has no row to store facts on (``provider_id`` is empty).
    """
    try:
        from core.models.config import ModelConfigService

        cfg = ModelConfigService.get_instance().resolve("embedding")
        if cfg:
            extra = cfg.extra or {}
            return cfg.base_url.rstrip("/"), cfg.model_name, cfg.api_key, extra, cfg.provider_id
    except Exception as fallback_error:
        from core.infra.failures import record_best_effort_failure

        record_best_effort_failure("core.models.embedding_facts:_resolve", fallback_error)
    extra = {_TARGET_KEY: os.getenv("MEM0_EMBED_DIMS", "")}
    return (
        os.getenv("MEM0_EMBED_URL", "").rstrip("/"),
        os.getenv("MEM0_EMBED_MODEL", ""),
        os.getenv("MEM0_EMBED_API_KEY", ""),
        extra,
        "",
    )


def _settle_now(base_url: str, api_key: str, model: str, extra: dict, provider_id: str) -> EmbeddingFacts:
    """First-use fallback when neither save nor startup could settle the facts."""
    target = target_dimension(extra)
    key = _fingerprint(base_url, model, target)
    state = process_state()
    with state.lock:
        known = state.facts.get(key)
        if known is not None:
            return known
        failed = state.failed_at.get(key)
        if failed is not None and time.monotonic() - failed < DIM_PROBE_RETRY_SECONDS:
            raise EmbeddingFactsUnavailable(
                f"向量模型 {model} 的输出维度尚未探明且暂时无法连接，请检查向量模型配置后重试。"
            )
        facts = probe_embedding_facts(base_url, api_key, model, target)
        if facts is None:
            state.failed_at[key] = time.monotonic()
            raise EmbeddingFactsUnavailable(
                f"向量模型 {model} 的输出维度尚未探明且暂时无法连接，请检查向量模型配置后重试。"
            )
        state.failed_at.pop(key, None)
        state.facts[key] = facts
    _log_settled(model, facts, target, "settled on first use")
    if provider_id:
        try:
            from core.db import engine

            with engine.SessionLocal() as db:
                _persist(db, provider_id, base_url, model, target, facts)
        except Exception as exc:
            logger.warning("[embedding] could not persist facts for %s: %s", model, exc)
    else:
        logger.info("[embedding] %s is env-configured; facts kept for this process only", model)
    return facts


def active_embedding() -> ActiveEmbedding:
    """The configured embedding endpoint and how to call it.

    Settled case: in-memory reads only. Raises ``RuntimeError`` when no embedding
    model is configured and ``EmbeddingFactsUnavailable`` when its facts are unknown
    and the endpoint cannot be probed right now.
    """
    base_url, model, api_key, extra, provider_id = _resolve()
    if not base_url:
        raise RuntimeError("Embedding model is not configured")
    facts = stored_facts(extra, base_url, model) or _settle_now(
        base_url, api_key, model, extra, provider_id
    )
    return ActiveEmbedding(base_url, model, api_key, spec_for(facts, target_dimension(extra)))


def embedding_request_extra(spec: EmbeddingSpec) -> dict[str, Any]:
    """Extra request-body fields for an embeddings call under ``spec``."""
    return {"dimensions": spec.request_dimensions} if spec.request_dimensions else {}

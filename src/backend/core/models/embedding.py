"""Call the configured embedding service."""
from __future__ import annotations
import logging

from core.models import embedding_facts
from core.models.service_endpoint import endpoint_headers, http_session
from core.config.settings import settings

logger = logging.getLogger(__name__)

def _embed_endpoint() -> tuple[str, dict, str, dict]:
    """Return ``(url, headers, model, extra_body)`` or raise when not configured / unsettled."""
    active = embedding_facts.active_embedding()
    return (
        f"{active.base_url}/embeddings",
        endpoint_headers(active.api_key, active.base_url),
        active.model_name,
        embedding_facts.embedding_request_extra(active.spec),
    )


def embed_request(
    url: str,
    headers: dict,
    inputs: list[str],
    embed_model: str,
    *,
    timeout: float | None = None,
    extra_body: dict | None = None,
) -> list[list[float]]:
    """Post a single embedding request and return vectors ordered by input index."""
    payload = {"input": inputs, "model": embed_model, **(extra_body or {})}
    resp = http_session().post(
        url,
        headers=headers,
        json=payload,
        timeout=timeout or settings.kb.embed_timeout_seconds,
    )
    resp.raise_for_status()
    return [item["embedding"] for item in sorted(resp.json()["data"], key=lambda row: row["index"])]


def embed_text(text: str, *, timeout: float | None = None) -> list[float]:
    """Call the configured embedding service and return a dense vector."""
    url, headers, embed_model, extra_body = _embed_endpoint()
    return embed_request(url, headers, [text], embed_model, timeout=timeout, extra_body=extra_body)[0]


def embed_batch(texts: list[str]) -> list[list[float]]:
    """Batch embed multiple texts, splitting into sub-batches with one-by-one fallback.

    A large document is split into hundreds or thousands of chunks. Sending the whole batch at once to a slow embedding
    model (e.g. 8B, ~0.45s/item serially) would time out the single request and fail the whole document's vectorization. So we
    split into sub-batches of _EMBED_BATCH_SIZE and request them one sub-batch at a time; if a sub-batch fails, we downgrade to
    embedding one item at a time within that sub-batch, preserving as many other chunks as possible so one timeout doesn't drag
    down the whole document. Only if the one-by-one attempt still fails do we re-raise (treated as a true failure).
    """
    url, headers, embed_model, extra_body = _embed_endpoint()

    results: list[list[float]] = []
    for start in range(0, len(texts), settings.kb.embed_batch_size):
        sub = texts[start : start + settings.kb.embed_batch_size]
        try:
            results.extend(embed_request(url, headers, sub, embed_model, extra_body=extra_body))
        except Exception as exc:
            logger.warning(
                "Sub-batch embed failed for [%d:%d] (%s); falling back to one-by-one",
                start,
                start + len(sub),
                exc,
            )
            for one in sub:
                results.extend(embed_request(url, headers, [one], embed_model, extra_body=extra_body))
    return results


def embedding_dim() -> int:
    """Width of the vectors the configured embedding model produces.

    Read from the facts settled when the model was saved (see
    ``core.models.embedding_facts``); never a configured guess. Raises when the
    model is not configured or its facts cannot be settled right now.
    """
    return embedding_facts.active_embedding().spec.dim

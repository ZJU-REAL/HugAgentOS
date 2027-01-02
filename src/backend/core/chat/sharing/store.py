"""Storage for chat share snapshots: Redis, with an in-process fallback."""

import json
from datetime import datetime
from typing import Any, Awaitable, Callable, Literal, Optional, TypeVar

from core.foundation.config.settings import settings
from core.foundation.infra.logging import get_logger
from core.foundation.infra.redis import get_redis
from core.foundation.infra.time import utc_now
from redis.exceptions import RedisError

logger = get_logger(__name__)

SHARE_REDIS_PREFIX = "chat_share:"
SHARE_META_REDIS_PREFIX = "chat_share_meta:"
_SHARE_VIEWS_REDIS_PREFIX = "chat_share_views:"
SHARE_HISTORY_REDIS_PREFIX = "chat_share_history:"
_MEMORY_SHARE_PAYLOADS: dict[str, dict] = {}
_MEMORY_SHARE_METADATA: dict[str, dict] = {}
_MEMORY_SHARE_VIEWS: dict[str, int] = {}
_MEMORY_SHARE_HISTORY: dict[str, list[tuple[float, str]]] = {}
_REDIS_FALLBACK_EXCEPTIONS = (RedisError, OSError, TimeoutError)
_T = TypeVar("_T")


def _share_key(share_id: str) -> str:
    return f"{SHARE_REDIS_PREFIX}{share_id}"


def _share_meta_key(share_id: str) -> str:
    return f"{SHARE_META_REDIS_PREFIX}{share_id}"


def _share_views_key(share_id: str) -> str:
    return f"{_SHARE_VIEWS_REDIS_PREFIX}{share_id}"


def _share_history_key(user_id: str) -> str:
    return f"{SHARE_HISTORY_REDIS_PREFIX}{user_id}"


def resolve_status(payload: dict, now: datetime) -> Literal["valid", "expired"]:
    if payload.get("revoked"):
        return "expired"
    expires_at_raw = payload.get("expires_at")
    if not expires_at_raw:
        return "valid"
    try:
        expires_at = (
            datetime.fromisoformat(expires_at_raw) if isinstance(expires_at_raw, str) else None
        )
    except ValueError:
        expires_at = None
    return "valid" if (expires_at and expires_at > now) else "expired"


def _use_memory_share_store() -> bool:
    return settings.session.store_type == "memory"


def _prune_memory_shares(now: datetime) -> None:
    expired = {
        sid for sid, p in _MEMORY_SHARE_PAYLOADS.items() if resolve_status(p, now) == "expired"
    }
    if not expired:
        return
    for sid in expired:
        _MEMORY_SHARE_PAYLOADS.pop(sid, None)
        _MEMORY_SHARE_METADATA.pop(sid, None)
        _MEMORY_SHARE_VIEWS.pop(sid, None)
    for uid, history in list(_MEMORY_SHARE_HISTORY.items()):
        kept = [(s, sid) for s, sid in history if sid not in expired]
        if kept:
            _MEMORY_SHARE_HISTORY[uid] = kept
        else:
            _MEMORY_SHARE_HISTORY.pop(uid, None)


def _dump(value: Optional[dict]) -> Optional[str]:
    return json.dumps(value, ensure_ascii=False) if value else None


async def _with_redis(
    redis_op: Callable[[Any], Awaitable[_T]],
    mem_op: Callable[[], _T],
    event: str,
    **log_kw: Any,
) -> _T:
    if _use_memory_share_store():
        return mem_op()
    try:
        return await redis_op(get_redis())
    except _REDIS_FALLBACK_EXCEPTIONS as exc:
        logger.warning(event, error=str(exc), **log_kw)
        return mem_op()


def _mem_put(store: dict[str, dict], share_id: str, value: dict) -> None:
    _prune_memory_shares(utc_now())
    store[share_id] = value


def _mem_get(store: dict[str, dict], share_id: str) -> Optional[str]:
    _prune_memory_shares(utc_now())
    return _dump(store.get(share_id))


def _mem_append_history(user_id: str, share_id: str, score: float) -> None:
    _prune_memory_shares(utc_now())
    history = [
        (s, sid) for s, sid in _MEMORY_SHARE_HISTORY.setdefault(user_id, []) if sid != share_id
    ]
    history.append((score, share_id))
    history.sort(key=lambda item: item[0], reverse=True)
    _MEMORY_SHARE_HISTORY[user_id] = history


def _drop_from_memory_history(user_id: str, share_id: str) -> None:
    history = _MEMORY_SHARE_HISTORY.get(user_id)
    if not history:
        return
    kept = [(s, sid) for s, sid in history if sid != share_id]
    if kept:
        _MEMORY_SHARE_HISTORY[user_id] = kept
    else:
        _MEMORY_SHARE_HISTORY.pop(user_id, None)


async def set_payload(share_id: str, payload: dict, ttl_seconds: Optional[int]) -> None:
    raw = json.dumps(payload, ensure_ascii=False)
    kw = {} if ttl_seconds is None else {"ex": ttl_seconds}
    await _with_redis(
        lambda r: r.set(_share_key(share_id), raw, **kw),
        lambda: _mem_put(_MEMORY_SHARE_PAYLOADS, share_id, payload),
        "chat_share_store_fallback_to_memory",
        share_id=share_id,
    )


async def set_metadata(share_id: str, metadata: dict) -> None:
    raw = json.dumps(metadata, ensure_ascii=False)
    await _with_redis(
        lambda r: r.set(_share_meta_key(share_id), raw),
        lambda: _mem_put(_MEMORY_SHARE_METADATA, share_id, metadata),
        "chat_share_meta_fallback_to_memory",
        share_id=share_id,
    )


async def count_view(share_id: str) -> None:
    """One more visit. A counter of its own: visitors never write the owner's record back."""

    def _mem_count() -> None:
        _MEMORY_SHARE_VIEWS[share_id] = _MEMORY_SHARE_VIEWS.get(share_id, 0) + 1

    await _with_redis(
        lambda r: r.incr(_share_views_key(share_id)),
        _mem_count,
        "chat_share_views_fallback_to_memory",
        share_id=share_id,
    )


async def get_views(share_ids: list[str]) -> list[int]:
    if not share_ids:
        return []
    counts = await _with_redis(
        lambda r: r.mget([_share_views_key(share_id) for share_id in share_ids]),
        lambda: [_MEMORY_SHARE_VIEWS.get(share_id) for share_id in share_ids],
        "chat_share_views_read_fallback_to_memory",
    )
    return [int(count or 0) for count in counts]


async def append_history(user_id: str, share_id: str, score: float) -> None:
    await _with_redis(
        lambda r: r.zadd(_share_history_key(user_id), {share_id: score}),
        lambda: _mem_append_history(user_id, share_id, score),
        "chat_share_history_fallback_to_memory",
        user_id=user_id,
        share_id=share_id,
    )


async def get_payload(share_id: str) -> Optional[str]:
    return await _with_redis(
        lambda r: r.get(_share_key(share_id)),
        lambda: _mem_get(_MEMORY_SHARE_PAYLOADS, share_id),
        "chat_share_payload_read_fallback_to_memory",
        share_id=share_id,
    )


async def get_metadata(share_id: str) -> Optional[str]:
    return await _with_redis(
        lambda r: r.get(_share_meta_key(share_id)),
        lambda: _mem_get(_MEMORY_SHARE_METADATA, share_id),
        "chat_share_meta_read_fallback_to_memory",
        share_id=share_id,
    )


async def delete_payload(share_id: str) -> None:
    await _with_redis(
        lambda r: r.delete(_share_key(share_id)),
        lambda: _MEMORY_SHARE_PAYLOADS.pop(share_id, None),
        "chat_share_payload_delete_fallback_to_memory",
        share_id=share_id,
    )


async def delete_metadata(share_id: str) -> None:
    await _with_redis(
        lambda r: r.delete(_share_meta_key(share_id), _share_views_key(share_id)),
        lambda: (
            _MEMORY_SHARE_METADATA.pop(share_id, None),
            _MEMORY_SHARE_VIEWS.pop(share_id, None),
        ),
        "chat_share_meta_delete_fallback_to_memory",
        share_id=share_id,
    )


async def remove_history(user_id: str, share_id: str) -> None:
    await _with_redis(
        lambda r: r.zrem(_share_history_key(user_id), share_id),
        lambda: _drop_from_memory_history(user_id, share_id),
        "chat_share_history_delete_fallback_to_memory",
        user_id=user_id,
        share_id=share_id,
    )


async def list_share_ids(user_id: str) -> list[str]:
    async def _redis_list(r: Any) -> list[str]:
        return list(await r.zrevrange(_share_history_key(user_id), 0, -1))

    def _mem_list() -> list[str]:
        _prune_memory_shares(utc_now())
        return [sid for _, sid in _MEMORY_SHARE_HISTORY.get(user_id, [])]

    return await _with_redis(
        _redis_list,
        _mem_list,
        "chat_share_history_read_fallback_to_memory",
        user_id=user_id,
    )


def _loads_dict(raw: Optional[str]) -> Optional[dict]:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def load_open_payload(share_id: str) -> Optional[dict]:
    """Return the share's payload while a visitor may still open it, else ``None``."""
    payload = _loads_dict(await get_payload(share_id))
    if not payload or resolve_status(payload, utc_now()) != "valid":
        return None
    metadata = _loads_dict(await get_metadata(share_id))
    if metadata and metadata.get("revoked"):
        return None
    return payload

"""Storage for chat share snapshots: Redis, with an in-process fallback.

A share is two records: the payload (the frozen messages, expiring with the
link) and the metadata (owner, revoked flag, view count) that outlives the
payload so the owner's share list can still show expired links.
"""

import json
from datetime import datetime
from typing import Literal, Optional

from redis.exceptions import RedisError

from core.config.settings import settings
from core.infra.logging import get_logger
from core.infra.redis import get_redis
from core.infra.time import utc_now

logger = get_logger(__name__)

SHARE_REDIS_PREFIX = "chat_share:"
SHARE_META_REDIS_PREFIX = "chat_share_meta:"
SHARE_HISTORY_REDIS_PREFIX = "chat_share_history:"
_MEMORY_SHARE_PAYLOADS: dict[str, dict] = {}
_MEMORY_SHARE_METADATA: dict[str, dict] = {}
_MEMORY_SHARE_HISTORY: dict[str, list[tuple[float, str]]] = {}
_REDIS_FALLBACK_EXCEPTIONS = (RedisError, OSError, TimeoutError)


def _share_key(share_id: str) -> str:
    return f"{SHARE_REDIS_PREFIX}{share_id}"


def _share_meta_key(share_id: str) -> str:
    return f"{SHARE_META_REDIS_PREFIX}{share_id}"


def _share_history_key(user_id: str) -> str:
    return f"{SHARE_HISTORY_REDIS_PREFIX}{user_id}"



def resolve_status(payload: dict, now: datetime) -> Literal["valid", "expired"]:
    if payload.get("revoked"):
        return "expired"

    expires_at_raw = payload.get("expires_at")
    if not expires_at_raw:
        return "valid"
    try:
        expires_at = datetime.fromisoformat(expires_at_raw) if isinstance(expires_at_raw, str) else None
    except ValueError:
        expires_at = None

    if expires_at and expires_at > now:
        return "valid"
    return "expired"



def _use_memory_share_store() -> bool:
    return settings.session.store_type == "memory"


def _prune_memory_shares(now: datetime) -> None:
    expired_share_ids = [
        share_id
        for share_id, payload in _MEMORY_SHARE_PAYLOADS.items()
        if resolve_status(payload, now) == "expired"
    ]
    for share_id in expired_share_ids:
        _MEMORY_SHARE_PAYLOADS.pop(share_id, None)
        _MEMORY_SHARE_METADATA.pop(share_id, None)

    if not expired_share_ids:
        return

    expired_set = set(expired_share_ids)
    for user_id, history in list(_MEMORY_SHARE_HISTORY.items()):
        next_history = [(score, share_id) for score, share_id in history if share_id not in expired_set]
        if next_history:
            _MEMORY_SHARE_HISTORY[user_id] = next_history
        else:
            _MEMORY_SHARE_HISTORY.pop(user_id, None)


async def set_payload(share_id: str, payload: dict, ttl_seconds: Optional[int]) -> None:
    if _use_memory_share_store():
        _prune_memory_shares(utc_now())
        _MEMORY_SHARE_PAYLOADS[share_id] = payload
        return

    redis = get_redis()
    try:
        if ttl_seconds is None:
            await redis.set(_share_key(share_id), json.dumps(payload, ensure_ascii=False))
        else:
            await redis.set(_share_key(share_id), json.dumps(payload, ensure_ascii=False), ex=ttl_seconds)
        return
    except _REDIS_FALLBACK_EXCEPTIONS as exc:
        logger.warning("chat_share_store_fallback_to_memory", share_id=share_id, error=str(exc))

    _prune_memory_shares(utc_now())
    _MEMORY_SHARE_PAYLOADS[share_id] = payload


async def set_metadata(share_id: str, metadata: dict) -> None:
    if _use_memory_share_store():
        _prune_memory_shares(utc_now())
        _MEMORY_SHARE_METADATA[share_id] = metadata
        return

    redis = get_redis()
    try:
        await redis.set(_share_meta_key(share_id), json.dumps(metadata, ensure_ascii=False))
        return
    except _REDIS_FALLBACK_EXCEPTIONS as exc:
        logger.warning("chat_share_meta_fallback_to_memory", share_id=share_id, error=str(exc))

    _prune_memory_shares(utc_now())
    _MEMORY_SHARE_METADATA[share_id] = metadata


async def append_history(user_id: str, share_id: str, score: float) -> None:
    if _use_memory_share_store():
        _prune_memory_shares(utc_now())
        history = _MEMORY_SHARE_HISTORY.setdefault(user_id, [])
        history = [
            (existing_score, existing_share_id)
            for existing_score, existing_share_id in history
            if existing_share_id != share_id
        ]
        history.append((score, share_id))
        history.sort(key=lambda item: item[0], reverse=True)
        _MEMORY_SHARE_HISTORY[user_id] = history
        return

    redis = get_redis()
    try:
        await redis.zadd(_share_history_key(user_id), {share_id: score})
        return
    except _REDIS_FALLBACK_EXCEPTIONS as exc:
        logger.warning("chat_share_history_fallback_to_memory", user_id=user_id, share_id=share_id, error=str(exc))

    _prune_memory_shares(utc_now())
    history = _MEMORY_SHARE_HISTORY.setdefault(user_id, [])
    history = [(existing_score, existing_share_id) for existing_score, existing_share_id in history if existing_share_id != share_id]
    history.append((score, share_id))
    history.sort(key=lambda item: item[0], reverse=True)
    _MEMORY_SHARE_HISTORY[user_id] = history


async def get_payload(share_id: str) -> Optional[str]:
    if _use_memory_share_store():
        _prune_memory_shares(utc_now())
        payload = _MEMORY_SHARE_PAYLOADS.get(share_id)
        return json.dumps(payload, ensure_ascii=False) if payload else None

    redis = get_redis()
    try:
        return await redis.get(_share_key(share_id))
    except _REDIS_FALLBACK_EXCEPTIONS as exc:
        logger.warning("chat_share_payload_read_fallback_to_memory", share_id=share_id, error=str(exc))

    _prune_memory_shares(utc_now())
    payload = _MEMORY_SHARE_PAYLOADS.get(share_id)
    return json.dumps(payload, ensure_ascii=False) if payload else None


async def get_metadata(share_id: str) -> Optional[str]:
    if _use_memory_share_store():
        _prune_memory_shares(utc_now())
        metadata = _MEMORY_SHARE_METADATA.get(share_id)
        return json.dumps(metadata, ensure_ascii=False) if metadata else None

    redis = get_redis()
    try:
        return await redis.get(_share_meta_key(share_id))
    except _REDIS_FALLBACK_EXCEPTIONS as exc:
        logger.warning("chat_share_meta_read_fallback_to_memory", share_id=share_id, error=str(exc))

    _prune_memory_shares(utc_now())
    metadata = _MEMORY_SHARE_METADATA.get(share_id)
    return json.dumps(metadata, ensure_ascii=False) if metadata else None


async def delete_payload(share_id: str) -> None:
    if _use_memory_share_store():
        _MEMORY_SHARE_PAYLOADS.pop(share_id, None)
        return

    redis = get_redis()
    try:
        await redis.delete(_share_key(share_id))
        return
    except _REDIS_FALLBACK_EXCEPTIONS as exc:
        logger.warning("chat_share_payload_delete_fallback_to_memory", share_id=share_id, error=str(exc))

    _MEMORY_SHARE_PAYLOADS.pop(share_id, None)


async def delete_metadata(share_id: str) -> None:
    if _use_memory_share_store():
        _MEMORY_SHARE_METADATA.pop(share_id, None)
        return

    redis = get_redis()
    try:
        await redis.delete(_share_meta_key(share_id))
        return
    except _REDIS_FALLBACK_EXCEPTIONS as exc:
        logger.warning("chat_share_meta_delete_fallback_to_memory", share_id=share_id, error=str(exc))

    _MEMORY_SHARE_METADATA.pop(share_id, None)


def _drop_from_memory_history(user_id: str, share_id: str) -> None:
    history = _MEMORY_SHARE_HISTORY.get(user_id)
    if not history:
        return
    next_history = [(score, existing_share_id) for score, existing_share_id in history if existing_share_id != share_id]
    if next_history:
        _MEMORY_SHARE_HISTORY[user_id] = next_history
    else:
        _MEMORY_SHARE_HISTORY.pop(user_id, None)


async def remove_history(user_id: str, share_id: str) -> None:
    if _use_memory_share_store():
        _drop_from_memory_history(user_id, share_id)
        return

    redis = get_redis()
    try:
        await redis.zrem(_share_history_key(user_id), share_id)
        return
    except _REDIS_FALLBACK_EXCEPTIONS as exc:
        logger.warning("chat_share_history_delete_fallback_to_memory", user_id=user_id, share_id=share_id, error=str(exc))

    _drop_from_memory_history(user_id, share_id)


async def list_share_ids(user_id: str) -> list[str]:
    if _use_memory_share_store():
        _prune_memory_shares(utc_now())
        return [share_id for _, share_id in _MEMORY_SHARE_HISTORY.get(user_id, [])]

    redis = get_redis()
    try:
        share_ids = await redis.zrevrange(_share_history_key(user_id), 0, -1)
        return list(share_ids)
    except _REDIS_FALLBACK_EXCEPTIONS as exc:
        logger.warning("chat_share_history_read_fallback_to_memory", user_id=user_id, error=str(exc))

    _prune_memory_shares(utc_now())
    return [share_id for _, share_id in _MEMORY_SHARE_HISTORY.get(user_id, [])]


async def load_open_payload(share_id: str) -> Optional[dict]:
    """The share's payload while a visitor may still open it, else ``None``.

    Expired, revoked, missing and corrupt shares all read as ``None``: a visitor
    learns only that the link no longer works.
    """
    raw = await get_payload(share_id)
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or resolve_status(payload, utc_now()) != "valid":
        return None
    raw_meta = await get_metadata(share_id)
    if raw_meta:
        try:
            metadata = json.loads(raw_meta)
        except json.JSONDecodeError:
            metadata = None
        if isinstance(metadata, dict) and metadata.get("revoked"):
            return None
    return payload

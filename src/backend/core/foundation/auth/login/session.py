"""Session management backed by Redis or in-process memory (+ optional file persistence)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from core.foundation.config.settings import settings
from core.foundation.config.store import system_config
from core.foundation.infra.logging import get_logger
from core.foundation.infra.redis import get_redis

logger = get_logger(__name__)

SESSION_KEY_PREFIX = "jx:session:"
_SCAN_BATCH = 500  # session keys read per round trip while looking for one user's sessions
_PERSIST_RENEWAL_INTERVAL_SECONDS = 300.0
_PERSIST_WRITE_LOCK = threading.Lock()


def _ttl_seconds() -> int:
    return int(settings.session.ttl_hours * 3600)


def remember_ttl_seconds() -> int:
    """Session "remember me" duration (seconds), defaulting to 30 days."""
    days = 30.0
    try:
        if raw := system_config.SystemConfigService.get_instance().get("auth.remember_me_days", "30"):
            days = float(raw)
    except Exception:  # noqa: BLE001
        days = 30.0
    return int((days if days > 0 else 30.0) * 86400)


def _resolve_ttl(ttl_seconds: Optional[int]) -> int:
    return int(ttl_seconds) if ttl_seconds and ttl_seconds > 0 else _ttl_seconds()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _use_memory_store() -> bool:
    return settings.session.store_type == "memory"


def _persist_path() -> Optional[Path]:
    raw = settings.session.persist_path
    return Path(raw) if raw else None


def _read_persisted(path: Path) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("session_persist_unreadable", path=str(path), error=str(exc))
        return {}
    now = datetime.now(timezone.utc)
    sessions: dict[str, dict[str, Any]] = {}
    for token_hash, entry in (raw.items() if isinstance(raw, dict) else ()):
        try:
            payload, expires_at = entry["payload"], datetime.fromisoformat(entry["expires_at"])
        except (KeyError, TypeError, ValueError):
            continue
        if isinstance(payload, dict) and expires_at > now:
            sessions[token_hash] = {"payload": payload, "expires_at": expires_at}
    return sessions


def _memory_sessions() -> dict[str, dict[str, Any]]:
    state = process_state()
    if (path := _persist_path()) is not None and not state.persist_loaded:
        state.persist_loaded = True
        state.MEMORY_SESSIONS.update(_read_persisted(path))
    return state.MEMORY_SESSIONS


def _write_persisted(path: Path, snapshot: dict[str, Any], generation: int) -> None:
    with _PERSIST_WRITE_LOCK:
        state = process_state()
        if generation <= state.persist_written_generation:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        state.persist_written_generation = generation


async def _persist_memory_sessions() -> None:
    path = _persist_path()
    if path is None:
        return
    state = process_state()
    state.persist_generation += 1
    state.persisted_at = time.monotonic()
    snapshot = {
        h: {"payload": e["payload"], "expires_at": e["expires_at"].isoformat()}
        for h, e in _memory_sessions().items()
    }
    try:
        await asyncio.to_thread(_write_persisted, path, snapshot, state.persist_generation)
    except OSError as exc:
        logger.warning("session_persist_failed", path=str(path), error=str(exc))


def _prune_expired_memory_sessions() -> None:
    now = datetime.now(timezone.utc)
    sessions = _memory_sessions()
    for key in [k for k, v in sessions.items() if v.get("expires_at") and v["expires_at"] <= now]:
        sessions.pop(key, None)


def generate_token() -> str:
    return secrets.token_urlsafe(32)


async def create_session(user_data: Dict[str, Any], ttl_seconds: Optional[int] = None) -> str:
    """Create a new session and return the raw cookie token."""
    token = generate_token()
    token_hash = hash_token(token)
    ttl = _resolve_ttl(ttl_seconds)
    now = datetime.now(timezone.utc)
    payload = {
        "user_id": user_data["user_id"], "user_center_id": user_data.get("user_center_id", ""),
        "username": user_data.get("username", ""), "email": user_data.get("email"),
        "avatar_url": user_data.get("avatar_url"), "sso_token": user_data.get("sso_token"),
        "ttl_seconds": ttl, "created_at": now.isoformat(),
    }
    if _use_memory_store():
        _prune_expired_memory_sessions()
        _memory_sessions()[token_hash] = {"payload": payload, "expires_at": now + timedelta(seconds=ttl)}
        await _persist_memory_sessions()
        logger.info("session_created", user_id=payload["user_id"], ttl=ttl, store="memory")
        return token
    await get_redis().set(f"{SESSION_KEY_PREFIX}{token_hash}", json.dumps(payload, ensure_ascii=False), ex=ttl)
    logger.info("session_created", user_id=payload["user_id"], ttl=ttl)
    return token


async def validate_session(token: str) -> Optional[Dict[str, Any]]:
    """Validate a session token and perform sliding-window TTL renewal."""
    token_hash = hash_token(token)
    key = f"{SESSION_KEY_PREFIX}{token_hash}"
    if _use_memory_store():
        _prune_expired_memory_sessions()
        entry = _memory_sessions().get(token_hash)
        if entry is None:
            return None
        renew_ttl = _resolve_ttl(entry["payload"].get("ttl_seconds"))
        entry["expires_at"] = datetime.now(timezone.utc) + timedelta(seconds=renew_ttl)
        if time.monotonic() - process_state().persisted_at >= _PERSIST_RENEWAL_INTERVAL_SECONDS:
            await _persist_memory_sessions()
        return dict(entry["payload"])

    r = get_redis()
    raw = await r.get(key)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.warning("session_data_corrupt", token_hash=token_hash[:8])
        await r.delete(key)
        return None
    await r.expire(key, _resolve_ttl(data.get("ttl_seconds")))
    return data


async def find_session_by_hash(token_hash: str) -> Optional[Dict[str, Any]]:
    """Read an existing session without renewing its lifetime."""
    if len(token_hash) != 64 or any(c not in "0123456789abcdef" for c in token_hash):
        return None
    if _use_memory_store():
        _prune_expired_memory_sessions()
        entry = _memory_sessions().get(token_hash)
        return dict(entry["payload"]) if entry else None
    raw = await get_redis().get(f"{SESSION_KEY_PREFIX}{token_hash}")
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    return data if isinstance(data, dict) else None


async def revoke_session(token: str) -> bool:
    """Delete a session and notify the resource owner if present."""
    token_hash = hash_token(token)
    data = await find_session_by_hash(token_hash)
    if _use_memory_store():
        deleted = _memory_sessions().pop(token_hash, None) is not None
        if deleted:
            await _persist_memory_sessions()
    else:
        deleted = bool(await get_redis().delete(f"{SESSION_KEY_PREFIX}{token_hash}"))
    if deleted:
        logger.info("session_revoked", token_hash=token_hash[:8])
        if data and data.get("user_id"):
            await _release_session_resources(data["user_id"], [token_hash])
    return bool(deleted)


async def _release_session_resources(user_id: str, token_hashes: Iterable[str]) -> None:
    from core.foundation.harness.registry.resource_owners import resource_owner

    for token_hash in token_hashes:
        try:
            await resource_owner().revoke_session(user_id, token_hash)
        except Exception as exc:
            logger.warning("workbench_logout_cleanup_pending", user_id=user_id, error_type=type(exc).__name__)


async def revoke_user_sessions(user_id: str) -> int:
    """End every session of a user; returns how many there were.

    Commit what makes the user unable to sign in first: a session created after this has read
    the store stays. Reads all sessions, so signing in and validating keep no per-user index:
    this runs only when an administrator disables, deletes or resets an account.
    """
    if _use_memory_store():
        sessions = _memory_sessions()
        hashes = [h for h, entry in list(sessions.items()) if entry["payload"].get("user_id") == user_id]
        for token_hash in hashes:
            sessions.pop(token_hash, None)
        if hashes:
            await _persist_memory_sessions()
    else:
        r = get_redis()
        hashes, batch = [], []

        async def collect() -> None:
            for key, raw in zip(batch, await r.mget(batch)):
                if _session_owner(raw) == user_id:
                    hashes.append(key.removeprefix(SESSION_KEY_PREFIX))
            batch.clear()

        async for key in r.scan_iter(match=f"{SESSION_KEY_PREFIX}*", count=_SCAN_BATCH):
            batch.append(key.decode() if isinstance(key, bytes) else key)
            if len(batch) >= _SCAN_BATCH:
                await collect()
        if batch:
            await collect()
        hashes = list(dict.fromkeys(hashes))  # SCAN may return a key twice
        if hashes:
            await r.delete(*(SESSION_KEY_PREFIX + token_hash for token_hash in hashes))
    logger.info("user_sessions_revoked", user_id=user_id, count=len(hashes))
    await _release_session_resources(user_id, hashes)
    return len(hashes)


def _session_owner(raw: Any) -> Optional[str]:
    try:
        payload = json.loads(raw) if raw is not None else None
    except (json.JSONDecodeError, TypeError):
        return None
    return payload.get("user_id") if isinstance(payload, dict) else None


def session_cookie_params(ttl_seconds: Optional[int] = None) -> Dict[str, Any]:
    return {
        "key": settings.session.cookie_name, "max_age": _resolve_ttl(ttl_seconds), "path": "/",
        "secure": settings.session.cookie_secure, "httponly": settings.session.cookie_httponly,
        "samesite": settings.session.cookie_samesite, "domain": settings.session.cookie_domain,
    }


def expires_at_iso(ttl_seconds: Optional[int] = None) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=_resolve_ttl(ttl_seconds))).isoformat()


@dataclass
class SessionState:
    MEMORY_SESSIONS: dict[str, dict[str, Any]] = field(default_factory=dict)
    persist_loaded: bool = False
    persisted_at: float = 0.0
    persist_generation: int = 0
    persist_written_generation: int = 0


_STATE = SessionState()


def process_state() -> SessionState:
    return _STATE

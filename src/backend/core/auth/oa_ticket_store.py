"""One-time ticket store for OA redirect login.

Used by the "backend exchanges ticket + browser redirect" flow: the OA backend
server calls ``/v1/auth/oa/login`` to obtain a ticket, then redirects the user's
browser to ``/v1/auth/oa/callback?ticket=...`` to exchange it for a session cookie.

Ticket properties (security-critical):
  - random token, carries no plaintext user information; only its sha256 is stored;
  - single use: atomic GET+DEL on consume, prevents replay;
  - short-lived: ``OA_SSO_TICKET_TTL_SECONDS`` (default 60s).

Degrades to in-process storage without Redis (dev/single-instance only).
"""
from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from core.config.settings import settings
from core.infra.logging import get_logger

logger = get_logger(__name__)

TICKET_KEY_PREFIX = "jx:oa_ticket:"


def _ttl_seconds() -> int:
    return int(settings.oa_sso.ticket_ttl_seconds)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _use_memory_store() -> bool:
    return settings.session.store_type == "memory"


def _prune_expired_memory() -> None:
    now = datetime.now(timezone.utc)
    for key in [k for k, v in process_state().MEMORY_TICKETS.items() if v.get("expires_at") and v["expires_at"] <= now]:
        process_state().MEMORY_TICKETS.pop(key, None)


async def issue_ticket(payload: Dict[str, Any]) -> str:
    """Issue a one-time ticket, return the raw token (placed in the redirect URL's ?ticket=).

    ``payload`` only needs the minimal information required to exchange for a session
    (e.g. internal user_id, dept_id).
    """
    token = secrets.token_urlsafe(32)
    key = _hash(token)
    ttl = _ttl_seconds()
    body = {**payload, "issued_at": datetime.now(timezone.utc).isoformat()}

    if _use_memory_store():
        _prune_expired_memory()
        process_state().MEMORY_TICKETS[key] = {
            "payload": body,
            "expires_at": datetime.now(timezone.utc) + timedelta(seconds=ttl),
        }
        logger.info("oa_ticket_issued", user_id=body.get("user_id"), ttl=ttl, store="memory")
        return token

    from core.infra.redis import get_redis
    await get_redis().set(f"{TICKET_KEY_PREFIX}{key}", json.dumps(body, ensure_ascii=False), ex=ttl)
    logger.info("oa_ticket_issued", user_id=body.get("user_id"), ttl=ttl)
    return token


async def consume_ticket(token: str) -> Optional[Dict[str, Any]]:
    """Atomically consume a ticket: delete on hit (single use). Returns payload or None (invalid/expired/already used)."""
    if not token:
        return None
    key = _hash(token)

    if _use_memory_store():
        _prune_expired_memory()
        entry = process_state().MEMORY_TICKETS.pop(key, None)
        return dict(entry["payload"]) if entry else None

    from core.infra.redis import get_redis

    # GETDEL atomically fetches and deletes (redis ≥ 6.2); prevents concurrent replay
    raw = await get_redis().getdel(f"{TICKET_KEY_PREFIX}{key}")
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.warning("oa_ticket_corrupt", token_hash=key[:8])
        return None


@dataclass
class OaTicketStoreState:
    MEMORY_TICKETS: dict[str, dict[str, Any]] = field(default_factory=lambda: {})


_STATE = OaTicketStoreState()


def process_state() -> OaTicketStoreState:
    return _STATE

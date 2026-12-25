"""One-time ticket store for local-account and mock-SSO login.

It lives in core so edition authentication can validate tickets without importing an
API route module; the unified login route and the mock SSO route both use it.

The ticket is issued by ``POST /login`` and redeemed by a *separate* request (the
frontend posts it to ``/v1/auth/ticket/exchange``), possibly on another uvicorn worker:
an in-process dict would lose roughly ``1 - 1/N`` of all logins. It is therefore kept in
Redis: sha256 of the token as the key, atomic GETDEL on consume, TTL-bounded. In-process
storage without Redis is sound because :mod:`core.infra.worker_count` clamps such a
deployment to one worker.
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

TICKET_KEY_PREFIX = "jx:login_ticket:"
TICKET_TTL = 300  # seconds
TICKET_PREFIX = "mock_ticket_"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _use_memory_store() -> bool:
    return settings.session.store_type == "memory"


def _prune_expired_memory() -> None:
    now = datetime.now(timezone.utc)
    for key in [k for k, v in process_state().MEMORY_TICKETS.items() if v["expires_at"] <= now]:
        process_state().MEMORY_TICKETS.pop(key, None)


def is_local_ticket(ticket: str) -> bool:
    """Return whether a credential belongs to this login ticket namespace."""
    return bool(ticket) and ticket.startswith(TICKET_PREFIX)


async def generate_ticket(user_info: Dict[str, Any]) -> str:
    """Issue a one-time ticket for the given user; returns the raw token."""
    token = f"{TICKET_PREFIX}{secrets.token_urlsafe(16)}"
    key = _hash(token)

    if _use_memory_store():
        _prune_expired_memory()
        process_state().MEMORY_TICKETS[key] = {
            "user_info": dict(user_info),
            "expires_at": datetime.now(timezone.utc) + timedelta(seconds=TICKET_TTL),
        }
        return token

    from core.infra.redis import get_redis

    await get_redis().set(
        f"{TICKET_KEY_PREFIX}{key}",
        json.dumps(user_info, ensure_ascii=False, default=str),
        ex=TICKET_TTL,
    )
    return token


async def consume_ticket(ticket: str) -> Optional[Dict[str, Any]]:
    """Atomically consume a ticket (single use). Returns user info or None."""
    if not ticket:
        return None
    key = _hash(ticket)

    if _use_memory_store():
        _prune_expired_memory()
        entry = process_state().MEMORY_TICKETS.pop(key, None)
        return dict(entry["user_info"]) if entry else None

    from core.infra.redis import get_redis

    raw = await get_redis().getdel(f"{TICKET_KEY_PREFIX}{key}")
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.warning("login_ticket_corrupt", token_hash=key[:8])
        return None


@dataclass
class MockTicketStoreState:
    MEMORY_TICKETS: Dict[str, Dict[str, Any]] = field(default_factory=lambda: {})


_STATE = MockTicketStoreState()


def process_state() -> MockTicketStoreState:
    return _STATE

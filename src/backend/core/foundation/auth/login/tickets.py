"""Single-use login tickets: only a hash of the token is stored, and reading a ticket removes it.

Two flows use them. ``POST /login`` of a local account issues one, which the frontend posts to
``/v1/auth/ticket/exchange``. The OA backend calls ``/v1/auth/oa/login`` for one and redirects the
browser to ``/v1/auth/oa/callback?ticket=...``.

A ticket is issued by one request and redeemed by another, possibly on another uvicorn worker, so
it lives in Redis (atomic GETDEL, TTL-bounded); an in-process dict would lose roughly ``1 - 1/N``
of all logins. In-process storage without Redis is sound because :mod:`core.foundation.infra.worker_count`
clamps such a deployment to one worker.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from core.foundation.config.settings import settings
from core.foundation.infra.logging import get_logger
from core.foundation.infra.redis import get_redis
from core.foundation.infra.time import utc_now

logger = get_logger(__name__)

_LOGIN_TICKET_TTL_SECONDS = 300
_LOGIN_TICKET_PREFIX = "login_ticket_"


def uses_memory_store() -> bool:
    return settings.session.store_type == "memory"


class OneTimeTickets:
    """The tickets of one login flow, under their own key prefix."""

    def __init__(self, key_prefix: str, *, corrupt_event: str) -> None:
        self._key_prefix = key_prefix
        self._corrupt_event = corrupt_event
        #: token hash → (payload, expiry), used only without Redis.
        self.memory: Dict[str, tuple[Dict[str, Any], datetime]] = {}

    def _prune(self) -> None:
        now = utc_now()
        for key in [k for k, (_, expires_at) in self.memory.items() if expires_at <= now]:
            self.memory.pop(key, None)

    async def store(self, token: str, payload: Dict[str, Any], ttl: int) -> None:
        key = hashlib.sha256(token.encode()).hexdigest()
        if uses_memory_store():
            self._prune()
            self.memory[key] = (dict(payload), utc_now() + timedelta(seconds=ttl))
            return
        value = json.dumps(payload, ensure_ascii=False, default=str)
        await get_redis().set(f"{self._key_prefix}{key}", value, ex=ttl)

    async def consume(self, token: str) -> Optional[Dict[str, Any]]:
        """The ticket's payload, once; None when it is unknown, expired or already used."""
        if not token:
            return None
        key = hashlib.sha256(token.encode()).hexdigest()
        if uses_memory_store():
            self._prune()
            entry = self.memory.pop(key, None)
            return entry[0] if entry else None
        raw = await get_redis().getdel(f"{self._key_prefix}{key}")
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            logger.warning(self._corrupt_event, token_hash=key[:8])
            return None


login_tickets = OneTimeTickets("jx:login_ticket:", corrupt_event="login_ticket_corrupt")
oa_tickets = OneTimeTickets("jx:oa_ticket:", corrupt_event="oa_ticket_corrupt")


def is_login_ticket(token: str) -> bool:
    """Whether a credential names a ticket of the local login, not one of the remote SSO."""
    return bool(token) and token.startswith(_LOGIN_TICKET_PREFIX)


async def issue_login_ticket(user_info: Dict[str, Any]) -> str:
    token = f"{_LOGIN_TICKET_PREFIX}{secrets.token_urlsafe(16)}"
    await login_tickets.store(token, user_info, _LOGIN_TICKET_TTL_SECONDS)
    return token


async def issue_oa_ticket(payload: Dict[str, Any]) -> str:
    """``payload`` needs only what the callback turns into a session (user_id, dept_id)."""
    token = secrets.token_urlsafe(32)
    ttl = int(settings.oa_sso.ticket_ttl_seconds)
    await oa_tickets.store(token, {**payload, "issued_at": utc_now().isoformat()}, ttl)
    where = {"store": "memory"} if uses_memory_store() else {}
    logger.info("oa_ticket_issued", user_id=payload.get("user_id"), ttl=ttl, **where)
    return token

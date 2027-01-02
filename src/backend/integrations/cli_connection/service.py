"""Shared base service and device-flow helpers for per-user CLI connections."""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence, Type

from core.foundation.db.threads import AsyncRepository
from integrations.cli_connection.parsing import make_qr_data_uri


def cancel_login_task(tasks: Dict[str, asyncio.Task], user_id: str) -> None:
    old = tasks.pop(user_id, None)
    if old is not None and not old.done():
        old.cancel()


def forget_login_task(tasks: Dict[str, asyncio.Task], user_id: str) -> None:
    """Called by a login task as it ends; a newer login may have taken its place meanwhile."""
    if tasks.get(user_id) is asyncio.current_task():
        del tasks[user_id]


def build_device_status_dict(
    record: Any,
    *,
    identity_fields: Sequence[str],
    log_tag: str,
) -> Dict[str, Any]:
    qr_target = record.login_verification_url_complete or record.login_verification_url
    payload: Dict[str, Any] = {"status": record.status}
    for field in identity_fields:
        payload[field] = getattr(record, field)
    payload.update(
        {
            "granted_scopes": list(record.granted_scopes or []),
            "verification_url": record.login_verification_url,
            "verification_url_complete": record.login_verification_url_complete,
            "qr_data_uri": (
                make_qr_data_uri(qr_target, log_tag=log_tag)
                if record.status == "pending"
                else None
            ),
            "user_code": record.login_user_code,
            "last_verified_at": (
                record.last_verified_at.isoformat() if record.last_verified_at else None
            ),
            "last_error": record.last_error,
        }
    )
    return payload


async def wait_until(
    predicate: Callable[[], Awaitable[bool]],
    *,
    attempts: int = 30,
    interval: float = 0.5,
) -> None:
    for _ in range(attempts):
        await asyncio.sleep(interval)
        if await predicate():
            break


class CliConnectionService:
    """Common async repository-backed base for DingTalk, Lark, and Email services."""

    repo_cls: Type[Any]

    def __init__(self):
        self.repo = AsyncRepository(self.repo_cls)

    async def _fresh(self, user_id: str):
        return await self.repo.ensure(user_id)

    def status_dict(self, record: Any) -> Dict[str, Any]:
        raise NotImplementedError

    async def _update_status(self, user_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Persist ``data`` and return the resulting status payload."""
        await self.repo.update(user_id, data)
        return self.status_dict(await self.repo.get(user_id))

    async def get_status(self, user_id: str) -> Dict[str, Any]:
        return self.status_dict(await self.repo.ensure(user_id))

    async def reconcile_probe_status(
        self,
        user_id: str,
        *,
        verify_fn: Callable[[str], Awaitable[str]],
        expired_error: str,
        active_tasks: Optional[Dict[str, asyncio.Task]] = None,
    ) -> Dict[str, Any]:
        record = await self._fresh(user_id)
        if active_tasks is not None and record.status == "pending" and user_id in active_tasks:
            return self.status_dict(record)
        verdict = await verify_fn(user_id)
        if verdict == "valid" and record.status != "connected":
            await self.repo.update(user_id, {"status": "connected", "last_error": None})
        elif verdict == "invalid" and record.status == "connected":
            await self.repo.update(user_id, {"status": "disconnected", "last_error": expired_error})
        return self.status_dict(await self.repo.get(user_id))

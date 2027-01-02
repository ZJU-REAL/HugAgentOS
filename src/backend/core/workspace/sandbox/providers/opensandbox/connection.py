"""The OpenSandbox controller: SDK connections, its sandbox inventory and its HTTP API."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, AsyncIterator

import httpx
from core.foundation.config.settings import settings
from core.foundation.infra.failures import record_best_effort_failure
from core.workspace.sandbox.constants import SNAPSHOT_MISSING
from core.workspace.sandbox.errors import SandboxError, SandboxNotFoundError

_PAGE_SIZE = 200
_MAX_PAGES = 50


def _raise_for_sandbox(
    response: Any, sandbox_id: str, action: str, *, include_body: bool = True
) -> None:
    """Raise SandboxNotFoundError on missing container 404 or SandboxError on >=400."""
    if response.status_code == 404:
        try:
            code = response.json().get("code")
        except (ValueError, AttributeError):
            code = None
        if code == "DOCKER::SANDBOX_NOT_FOUND":
            raise SandboxNotFoundError(f"sandbox {sandbox_id} no longer exists")
    if response.status_code >= 400:
        detail = f" {response.text[:300]}" if include_body else ""
        raise SandboxError(f"{action}: HTTP {response.status_code}{detail}")


async def iter_sandboxes(config: Any) -> AsyncIterator[tuple[Any, Any]]:
    """``(manager, info)`` of every sandbox the controller lists, each once."""
    from opensandbox import SandboxManager
    from opensandbox.models.sandboxes import SandboxFilter

    manager = await SandboxManager.create(config)
    seen = set()
    try:
        for page in range(1, _MAX_PAGES + 1):
            listed = await manager.list_sandbox_infos(
                SandboxFilter(page=page, page_size=_PAGE_SIZE)
            )
            for info in listed.sandbox_infos or ():
                if info.id not in seen:
                    seen.add(info.id)
                    yield manager, info
            pagination = getattr(listed, "pagination", None)
            if not listed.sandbox_infos or (pagination and not pagination.has_next_page):
                return
        raise SandboxError("controller inventory exceeded the pagination safety limit")
    finally:
        try:
            await manager.close()
        except Exception as fallback_error:  # noqa: BLE001
            record_best_effort_failure(f"{__name__}:iter_sandboxes", fallback_error)


class Controller:
    """One controller address, for the SDK and for the calls the SDK does not offer."""

    def __init__(self, domain: str, api_key: str, request_timeout_s: float) -> None:
        domain = domain.rstrip("/")
        self.url = domain if domain.startswith(("http://", "https://")) else "http://" + domain
        self._api_key = api_key
        self._request_timeout_s = request_timeout_s
        self._client: httpx.AsyncClient | None = None

    @classmethod
    def configured(cls) -> "Controller":
        s = settings.sandbox
        return cls(s.opensandbox_domain, s.opensandbox_api_key, s.opensandbox_request_timeout_s)

    def config(self) -> Any:
        from opensandbox.config import ConnectionConfig

        return ConnectionConfig(
            domain=self.url,
            api_key=self._api_key or None,
            use_server_proxy=True,
            request_timeout=timedelta(seconds=self._request_timeout_s),
        )

    def client(self) -> httpx.AsyncClient:
        """The shared HTTP client; it carries the controller key."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._request_timeout_s,
                headers={"OPEN-SANDBOX-API-KEY": self._api_key} if self._api_key else {},
            )
        return self._client

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    async def health(self) -> bool:
        try:
            return (await self.client().get(f"{self.url}/health", timeout=3)).status_code == 200
        except Exception:
            return False

    async def sandbox(self, sandbox_id: str) -> dict:
        """The controller's record of a sandbox; SandboxNotFoundError when it is gone."""
        response = await self.client().get(f"{self.url}/v1/sandboxes/{sandbox_id}")
        _raise_for_sandbox(
            response, sandbox_id, "sandbox metadata query failed", include_body=False
        )
        return response.json()

    async def renew(self, sandbox_id: str, expires_at: datetime) -> None:
        response = await self.client().post(
            f"{self.url}/v1/sandboxes/{sandbox_id}/renew-expiration",
            json={"expiresAt": expires_at.isoformat().replace("+00:00", "Z")},
        )
        _raise_for_sandbox(response, sandbox_id, "renew failed")

    async def take_snapshot(self, sandbox_id: str) -> str:
        """Ask for a snapshot; returns the accepted snapshot's id without waiting for it."""
        response = await self.client().post(
            f"{self.url}/v1/sandboxes/{sandbox_id}/snapshots", json={}
        )
        _raise_for_sandbox(response, sandbox_id, f"create snapshot failed (sandbox={sandbox_id})")
        data = response.json()
        snapshot_id = data.get("id") or data.get("snapshotId")
        if not snapshot_id:
            raise SandboxError(f"create snapshot returned no id (sandbox={sandbox_id}): {data!r}")
        return str(snapshot_id)

    async def snapshot_state(self, snapshot_id: str) -> str:
        response = await self.client().get(f"{self.url}/v1/snapshots/{snapshot_id}")
        if response.status_code == 404:
            return SNAPSHOT_MISSING
        if response.status_code >= 400:
            raise SandboxError(f"poll snapshot {snapshot_id} failed: HTTP {response.status_code}")
        return (response.json().get("status") or {}).get("state", "")

    async def delete_snapshot(self, snapshot_id: str) -> None:
        """Delete a snapshot; one that is already gone counts as deleted."""
        response = await self.client().delete(f"{self.url}/v1/snapshots/{snapshot_id}")
        if response.status_code >= 400 and response.status_code != 404:
            raise SandboxError(
                f"delete snapshot {snapshot_id} failed: HTTP {response.status_code} {response.text[:300]}"
            )

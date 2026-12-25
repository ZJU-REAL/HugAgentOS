"""OpenSandbox SDK connection and endpoint configuration."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Any

from core.config.settings import settings
from core.sandbox.providers.opensandbox.runtime import logger


class _OpenSandboxConnectionMixin:
    def _install_endpoint_fastpath(self) -> None:
        """Skip slow GET /endpoints/{port} in insecure mode by constructing proxy URLs locally."""
        if os.getenv("DEPLOY_PROFILE") == "kubernetes" or not settings.sandbox.opensandbox_endpoint_fastpath_enabled:
            return
        if self._api_key:
            logger.info("[opensandbox] endpoint fastpath disabled (api_key set; cannot replicate server-side route headers)")
            return
        try:
            from opensandbox.adapters import sandboxes_adapter as _sa
            from opensandbox.models.sandboxes import SandboxEndpoint as _SE

            if getattr(_sa.SandboxesAdapter, "_jx_endpoint_fastpath", False):
                return
            original_get_endpoint = _sa.SandboxesAdapter.get_sandbox_endpoint

            async def _fast_get_sandbox_endpoint(
                _self: Any, sandbox_id: str, port: int, use_server_proxy: bool = False,
            ) -> Any:
                config = _self.connection_config
                if config.get_api_key():
                    return await original_get_endpoint(_self, sandbox_id, port, use_server_proxy)
                host = config.domain.split("://", 1)[-1].rstrip("/")
                return _SE(endpoint=f"{host}/sandboxes/{sandbox_id}/proxy/{port}", headers={})

            _sa.SandboxesAdapter.get_sandbox_endpoint = _fast_get_sandbox_endpoint
            _sa.SandboxesAdapter._jx_endpoint_fastpath = True
            logger.info("[opensandbox] endpoint fastpath installed (skip server /endpoints ~3.3s x2 per create)")
        except Exception as exc:  # noqa: BLE001
            logger.warning("[opensandbox] endpoint fastpath install failed (using SDK default): %s", exc)

    def _get_http_client(self) -> Any:
        import httpx

        if self._http_client is None:
            self._http_client = httpx.AsyncClient(
                timeout=self._request_timeout_s,
                headers={"OPEN-SANDBOX-API-KEY": self._api_key} if self._api_key else {},
            )
        return self._http_client

    def _make_config(self) -> Any:
        from opensandbox.config import ConnectionConfig

        return ConnectionConfig(
            domain=self._domain, api_key=self._api_key or None, use_server_proxy=True,
            request_timeout=timedelta(seconds=self._request_timeout_s),
        )

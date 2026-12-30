"""A separate access token for the command service (execd) of every sandbox.

execd runs commands as root for whoever can reach its port, and sandboxes share a container
network. The token is derived from the controller key and the sandbox's admission token, which
the controller keeps as metadata: any worker can derive it again, nothing is stored, and one
sandbox's token opens no other sandbox.
"""

from __future__ import annotations

import hashlib
import hmac
from collections import OrderedDict
from typing import Any, Mapping, Optional

from core.sandbox.constants import ADMISSION_TOKEN_KEY, EXECD_TOKEN_ENV, EXECD_TOKEN_HEADER
from core.sandbox.errors import SandboxConnectError

# Admission tokens never change during a sandbox's life. Bounded: an evicted entry is read again.
_ADMISSION_CACHE_MAX = 2048
_admissions: OrderedDict[tuple[str, str], str] = OrderedDict()


def _token(config: Any, admission: str) -> str:
    key = config.get_api_key()
    if not key:
        raise SandboxConnectError(
            "未配置 OPENSANDBOX_API_KEY：沙箱访问令牌由它派生，请设为随机值（openssl rand -hex 32）"
        )
    return hmac.new(key.encode(), f"execd:{admission}".encode(), hashlib.sha256).hexdigest()


def authorize(config: Any, metadata: Mapping[str, str]) -> dict[str, str]:
    """Let ``config`` call the sandbox carrying ``metadata``; returns the sandbox's own env."""
    admission = metadata.get(ADMISSION_TOKEN_KEY)
    if not admission:
        return {}  # created outside the admission ledger, so it was given no token
    token = _token(config, admission)
    config.headers = {**config.headers, EXECD_TOKEN_HEADER: token}
    return {EXECD_TOKEN_ENV: token}


def _remember(controller: str, sandbox_id: str, admission: str) -> None:
    _admissions[(controller, sandbox_id)] = admission
    _admissions.move_to_end((controller, sandbox_id))
    while len(_admissions) > _ADMISSION_CACHE_MAX:
        _admissions.popitem(last=False)


async def connect(sandbox_id: str, config: Any, *, metadata: Optional[Mapping[str, str]] = None, **options: Any) -> Any:
    """``Sandbox.connect`` with the sandbox's token; ``metadata`` saves a controller read."""
    from opensandbox import Sandbox, SandboxManager

    sandbox_id, controller = str(sandbox_id), config.get_base_url()
    if metadata is None:
        known = _admissions.get((controller, sandbox_id))
        if known is not None:
            metadata = {ADMISSION_TOKEN_KEY: known}
        else:
            manager = await SandboxManager.create(config)
            try:
                metadata = (await manager.get_sandbox_info(sandbox_id)).metadata or {}
            finally:
                await manager.close()
    authorize(config, metadata)
    if metadata.get(ADMISSION_TOKEN_KEY):
        _remember(controller, sandbox_id, metadata[ADMISSION_TOKEN_KEY])
    return await Sandbox.connect(sandbox_id, connection_config=config, **options)

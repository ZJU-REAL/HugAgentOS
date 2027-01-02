"""Shared credential, token-cache, HTTP, AES, and chunked-push helpers for channel adapters."""

from __future__ import annotations

import hashlib
import logging
import time
from typing import Any, Awaitable, Callable, Dict, Optional

import httpx
from core.foundation.infra.crypto import decrypt_secret
from core.foundation.infra.network.outbound_http import tls_context
from integrations.channels.protocol import SendResult, chunk_text

logger = logging.getLogger(__name__)


def decrypt_config_field(conn: Any, key: str) -> str:
    """Decrypt ``<key>_enc`` from ``conn.config`` (empty string when absent)."""
    cfg = conn.config if isinstance(conn.config, dict) else {}
    return decrypt_secret(cfg.get(f"{key}_enc")) or ""


async def cached_token(
    cache: Dict[str, tuple],
    app_id: str,
    secret: str,
    fetch: Callable[[], Awaitable[tuple[str, int]]],
    *,
    ttl_margin: int = 60,
) -> str:
    """Return a cached bearer/access token or fetch and cache ``(token, expires_in)``.

    The secret is part of the key: a token fetched with another secret neither proves
    a newly typed one right nor belongs to the app it was replaced for."""
    cache_key = app_id + ":" + hashlib.sha256((secret or "").encode()).hexdigest()
    cached = cache.get(cache_key)
    if cached and cached[1] > time.time() + ttl_margin:
        return cached[0]
    token, expires_in = await fetch()
    cache[cache_key] = (token, time.time() + int(expires_in))
    return token


async def cached_bot_id(
    cache: Dict[str, str],
    app_id: str,
    fetch: Callable[[], Awaitable[str]],
) -> str:
    """Return a stable per-app bot identity from ``cache`` or fetch it once."""
    cached = cache.get(app_id)
    if cached:
        return cached
    bot_id = await fetch()
    if bot_id:
        cache[app_id] = bot_id
    return bot_id


async def resolve_bot_mentioned(
    fetch_bot_id: Callable[[], Awaitable[str]],
    mentioned_ids: Optional[list],
    tag: str,
) -> bool:
    """Fail-open @-mention resolution shared by Lark and Slack group listeners."""
    try:
        bot_id = await fetch_bot_id()
    except Exception:  # noqa: BLE001
        logger.debug("[%s] 机器人身份获取失败，按「已被 @」处理", tag, exc_info=True)
        return True
    return not bot_id or bot_id in (mentioned_ids or [])


async def push_chunked(
    send_fn: Callable[[str], Awaitable[SendResult]],
    content: str,
    max_len: int,
    *,
    collect_continuations: bool = False,
    fallback_raw: bool = True,
) -> SendResult:
    """Split ``content`` by ``max_len`` and deliver sequentially, failing fast on chunk 0."""
    chunks = chunk_text(content, max_len)
    if not chunks and fallback_raw:
        chunks = [content]
    first: Optional[SendResult] = None
    cont: list[str] = []
    for i, chunk in enumerate(chunks):
        r = await send_fn(chunk)
        if i == 0:
            first = r
            if not r.success:
                return r
        elif collect_continuations and r.success and r.message_id:
            cont.append(r.message_id)
    if first is None:
        return SendResult.fail("unknown", "空内容")
    if collect_continuations and cont:
        first.continuation_ids.extend(cont)
    return first


async def http_json(
    method: str,
    url: str,
    *,
    timeout: float = 15,
    headers: Optional[Dict[str, str]] = None,
    json: Any = None,
    data: Any = None,
    params: Optional[Dict[str, Any]] = None,
    files: Any = None,
) -> tuple[int, Any]:
    """Perform a single async HTTP request and return ``(status_code, parsed_json)``."""
    async with httpx.AsyncClient(timeout=timeout, verify=tls_context()) as client:
        resp = await client.request(
            method, url, headers=headers, json=json, data=data, params=params, files=files
        )
    return resp.status_code, (resp.json() if resp.content else {})


def aes_cbc_pkcs7_decrypt(key: bytes, iv: bytes, ciphertext: bytes) -> bytes:
    """AES-CBC decrypt + strip PKCS7 padding (shared by Lark and WeCom webhooks)."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    plain = decryptor.update(ciphertext) + decryptor.finalize()
    return plain[: -plain[-1]]

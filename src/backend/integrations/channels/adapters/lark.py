"""Feishu (Lark) inbound channel adapter."""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Callable, Dict

from core.foundation.config.settings import settings
from integrations.channels.adapters._common import (
    cached_bot_id,
    cached_token,
    decrypt_config_field,
    http_json,
    resolve_bot_mentioned,
)
from integrations.channels.adapters.lark_delivery import LarkDelivery
from integrations.channels.adapters.lark_messages import LarkMessages
from integrations.channels.protocol import ChannelCaps, InboundMsg

logger = logging.getLogger(__name__)

_ws_loop_tls = threading.local()
_ws_proxy_installed = False
_ws_proxy_lock = threading.Lock()


class _PerThreadLoopProxy:
    """Forwards lark_oapi's global loop accesses to each worker thread's own event loop."""

    def __getattr__(self, name: str) -> Any:
        loop = getattr(_ws_loop_tls, "loop", None) or asyncio.get_event_loop()
        return getattr(loop, name)


def _install_ws_loop_proxy() -> None:
    global _ws_proxy_installed
    if _ws_proxy_installed:
        return
    with _ws_proxy_lock:
        if _ws_proxy_installed:
            return
        try:
            import lark_oapi.ws.client as _wsc

            _wsc.loop = _PerThreadLoopProxy()
            _ws_proxy_installed = True
        except Exception:  # noqa: BLE001
            pass


class LarkAdapter(LarkMessages, LarkDelivery):
    caps = ChannelCaps(
        channel_type="lark",
        max_message_len=4000,
        supports_markdown=False,
        supports_long_conn=True,
        supports_group_observe=True,
    )

    _token_cache: Dict[str, tuple] = {}
    _bot_id_cache: Dict[str, str] = {}

    @staticmethod
    def _app_secret(conn: Any) -> str:
        return decrypt_config_field(conn, "app_secret")

    @staticmethod
    def _encrypt_key(conn: Any) -> str:
        return decrypt_config_field(conn, "encrypt_key")

    async def _tenant_token(self, app_id: str, app_secret: str) -> str:
        async def _fetch() -> tuple[str, int]:
            _, data = await http_json(
                "POST",
                f"{settings.channels.lark_api_base}/open-apis/auth/v3/tenant_access_token/internal",
                timeout=10,
                json={"app_id": app_id, "app_secret": app_secret},
            )
            if data.get("code") != 0:
                raise RuntimeError(f"飞书 tenant_access_token 获取失败: {data.get('msg') or data}")
            return data["tenant_access_token"], int(data.get("expire", 7000))

        return await cached_token(self._token_cache, app_id, app_secret, _fetch)

    async def _auth_headers(self, conn: Any) -> Dict[str, str]:
        token = await self._tenant_token(conn.app_id, self._app_secret(conn))
        return {"Authorization": f"Bearer {token}"}

    async def validate_credentials(self, conn: Any) -> Dict[str, Any]:
        secret = self._app_secret(conn)
        if not conn.app_id or not secret:
            raise RuntimeError("缺少 App ID / App Secret")
        await self._tenant_token(conn.app_id, secret)
        return {"app_id": conn.app_id}

    async def resolve_addressed(self, conn: Any, inbound: InboundMsg) -> bool:
        return await resolve_bot_mentioned(lambda: self._bot_open_id(conn), inbound.mentioned_ids, "lark")

    async def _bot_open_id(self, conn: Any) -> str:
        async def _fetch() -> str:
            headers = await self._auth_headers(conn)
            _, data = await http_json(
                "GET",
                f"{settings.channels.lark_api_base}/open-apis/bot/v3/info",
                timeout=10,
                headers=headers,
            )
            return ((data or {}).get("bot") or {}).get("open_id") or ""

        return await cached_bot_id(self._bot_id_cache, conn.app_id, _fetch)

    def make_ws_client(self, conn: Any, on_message: Callable[[InboundMsg], None]) -> Any:
        try:
            import lark_oapi as lark
            from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("lark_oapi SDK 未安装，长连接不可用") from exc

        def _do_message(data: "P2ImMessageReceiveV1") -> None:
            try:
                inbound = self._inbound_from_sdk_event(conn, data)
                if inbound is not None:
                    on_message(inbound)
            except Exception:  # noqa: BLE001
                logger.exception("[lark] 长连接事件处理失败 channel_id=%s", conn.channel_id)

        handler = lark.EventDispatcherHandler.builder("", "").register_p2_im_message_receive_v1(_do_message).build()
        return lark.ws.Client(conn.app_id, self._app_secret(conn), event_handler=handler, log_level=lark.LogLevel.WARNING)

    def prepare_ws_thread(self, loop: Any) -> None:
        _install_ws_loop_proxy()
        _ws_loop_tls.loop = loop

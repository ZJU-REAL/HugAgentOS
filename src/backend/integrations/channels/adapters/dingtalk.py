"""DingTalk inbound channel adapter (Stream long connection + sessionWebhook/robot API)."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Callable, Dict, Optional

from integrations.channels.adapters._common import cached_token, decrypt_config_field, http_json
from integrations.channels.adapters.dingtalk_delivery import DingTalkDelivery
from integrations.channels.adapters.dingtalk_history import DingTalkHistory
from integrations.channels.constants import DINGTALK_API_BASE
from integrations.channels.markdown import downgrade_for_dingtalk
from integrations.channels.protocol import ChannelCaps, InboundMsg

logger = logging.getLogger(__name__)


class DingTalkAdapter(DingTalkHistory, DingTalkDelivery):
    caps = ChannelCaps(
        channel_type="dingtalk",
        max_message_len=4000,
        supports_markdown=True,
        splits_long_messages=False,
        supports_long_conn=True,
        supports_group_observe=True,
        bind_mode="credentials",
        credential_fields=("app_id", "app_secret"),
    )

    _token_cache: Dict[str, tuple] = {}
    _DWS_HISTORY_TIMEOUT_S = 8
    _DWS_DOWNLOAD_TIMEOUT_S = 45
    _DWS_FILE_RE = re.compile(
        r"\[(?P<kind>文件|图片)\]\s*(?P<name>.+?)\s+fileId:\s*(?P<fid>[A-Za-z0-9_\-]+)"
        r"(?:\s*注意[：:][^\n]*)?"
    )
    _DWS_DOC_RE = re.compile(r"https?://alidocs\.dingtalk\.com/i/nodes/(?P<node>[A-Za-z0-9_\-]+)")
    prepare_markdown = staticmethod(downgrade_for_dingtalk)

    @staticmethod
    def _app_secret(conn: Any) -> str:
        return decrypt_config_field(conn, "app_secret")

    async def _access_token(self, app_id: str, app_secret: str) -> str:
        async def _fetch() -> tuple[str, int]:
            _, data = await http_json(
                "POST",
                f"{DINGTALK_API_BASE}/v1.0/oauth2/accessToken",
                timeout=10,
                json={"appKey": app_id, "appSecret": app_secret},
            )
            token = data.get("accessToken")
            if not token:
                raise RuntimeError(f"钉钉 access_token 获取失败: {data}")
            return token, int(data.get("expireIn", 7000))

        return await cached_token(self._token_cache, app_id, _fetch)

    async def validate_credentials(self, conn: Any) -> Dict[str, Any]:
        secret = self._app_secret(conn)
        if not conn.app_id or not secret:
            raise RuntimeError("缺少 AppKey / AppSecret")
        await self._access_token(conn.app_id, secret)
        return {"app_id": conn.app_id}

    def verify_webhook(self, conn: Any, headers: Dict[str, str], body: bytes) -> bool:
        return True

    def parse_inbound(self, conn: Any, payload: Dict[str, Any]) -> Optional[InboundMsg]:
        msgtype = payload.get("msgtype")
        text = ""
        if msgtype == "text":
            text = ((payload.get("text") or {}).get("content") or "").strip()
        elif msgtype == "richText":
            parts = (payload.get("content") or {}).get("richText") or []
            text = " ".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")).strip()
        attachments = self._extract_attachments(msgtype, payload)
        if not text and not attachments:
            return None
        chat_type = "group" if str(payload.get("conversationType") or "1") == "2" else "p2p"
        conv_id = payload.get("conversationId") or ""
        return InboundMsg(
            channel_id=conn.channel_id,
            channel_type="dingtalk",
            text=text,
            chat_type=chat_type,
            external_conversation_id=conv_id,
            sender_id=payload.get("senderStaffId") or payload.get("senderId") or "",
            sender_name=payload.get("senderNick") or "",
            message_id=payload.get("msgId") or "",
            attachments=attachments,
            addressed_to_bot=True if chat_type == "p2p" else bool(payload.get("isInAtList", True)),
            raw={
                "dingtalk_session_webhook": payload.get("sessionWebhook") or "",
                "dingtalk_conversation_id": conv_id,
                "dingtalk_robot_code": payload.get("robotCode") or "",
                "dingtalk_sender": {
                    "union_id": payload.get("senderUnionId") or "",
                    "staff_id": payload.get("senderStaffId") or "",
                    "corp_id": payload.get("senderCorpId") or "",
                    "sender_id": payload.get("senderId") or "",
                },
            },
        )

    def make_ws_client(self, conn: Any, on_message: Callable[[InboundMsg], None]) -> Any:
        try:
            import dingtalk_stream
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("dingtalk-stream SDK 未安装，长连接不可用") from exc

        adapter, app_id, secret = self, conn.app_id, self._app_secret(conn)

        class _Handler(dingtalk_stream.ChatbotHandler):
            async def process(self, callback):  # type: ignore[override]
                try:
                    inbound = adapter.parse_inbound(conn, callback.data or {})
                    if inbound is not None:
                        on_message(inbound)
                except Exception:  # noqa: BLE001
                    logger.exception("[dingtalk] Stream 事件处理失败 channel_id=%s", conn.channel_id)
                return dingtalk_stream.AckMessage.STATUS_OK, "OK"

        def _build_client():
            sdk_logger = logging.getLogger("dingtalk_stream")
            sdk_logger.setLevel(logging.WARNING)
            client = dingtalk_stream.DingTalkStreamClient(
                dingtalk_stream.Credential(app_id, secret), logger=sdk_logger
            )
            client.register_callback_handler(dingtalk_stream.chatbot.ChatbotMessage.TOPIC, _Handler())
            return client

        return _DingTalkStreamRunner(_build_client)


class _DingTalkStreamRunner:
    """Wraps dingtalk-stream's async client.start() into blocking start() + stop()."""

    def __init__(self, build_client: Callable[[], Any]):
        self._build_client = build_client
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._client: Any = None
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            self._client = self._build_client()
            self._task = loop.create_task(self._client.start())
            loop.run_until_complete(self._task)
        except asyncio.CancelledError:
            pass
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:  # noqa: BLE001
                pass
            loop.close()

    def stop(self) -> None:
        loop, task, client = self._loop, self._task, self._client
        if loop is None or loop.is_closed():
            return

        def _cancel() -> None:
            ws = getattr(client, "websocket", None)
            if ws is not None:
                try:
                    asyncio.ensure_future(ws.close())
                except Exception:  # noqa: BLE001
                    pass
            if task is not None:
                task.cancel()

        try:
            loop.call_soon_threadsafe(_cancel)
        except Exception:  # noqa: BLE001
            pass

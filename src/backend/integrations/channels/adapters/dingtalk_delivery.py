"""DingTalk delivery behavior."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from integrations.channels.adapters._common import http_json, push_chunked
from integrations.channels.constants import DINGTALK_API_BASE
from integrations.channels.markdown import derive_title, downgrade_for_dingtalk
from integrations.channels.protocol import InboundMsg, SendResult

logger = logging.getLogger(__name__)


class DingTalkDelivery:
    @staticmethod
    def _session_webhook(inbound: InboundMsg) -> str:
        return (inbound.raw or {}).get("dingtalk_session_webhook") or ""

    async def _post_webhook(self, webhook: str, payload: Dict[str, Any]) -> SendResult:
        if not webhook:
            return SendResult.fail("forbidden", "缺少 sessionWebhook（可能已过期）")
        try:
            _, data = await http_json("POST", webhook, json=payload)
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", str(exc))
        if data.get("errcode", 0) == 0:
            return SendResult.ok()
        kind = "rate_limited" if data.get("errcode") in (130101, 88) else "unknown"
        return SendResult.fail(kind, f"errcode={data.get('errcode')} {data.get('errmsg')}")

    async def _deliver(
        self,
        conn: Any,
        inbound: InboundMsg,
        webhook_payload: Dict[str, Any],
        robot_key: str,
        robot_param: Dict[str, Any],
    ) -> SendResult:
        webhook = self._session_webhook(inbound)
        if webhook:
            return await self._post_webhook(webhook, webhook_payload)
        try:
            token = await self._access_token(conn.app_id, self._app_secret(conn))
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", str(exc))
        return await self._robot_send(token, conn, inbound, robot_key, robot_param)

    async def send_text(self, conn: Any, inbound: InboundMsg, text: str) -> SendResult:
        return await self._deliver(
            conn, inbound, {"msgtype": "text", "text": {"content": text}}, "sampleText", {"content": text}
        )

    async def send_markdown(self, conn: Any, inbound: InboundMsg, text: str) -> SendResult:
        md = downgrade_for_dingtalk(text)
        title = derive_title(md)
        return await self._deliver(
            conn,
            inbound,
            {"msgtype": "markdown", "markdown": {"title": title, "text": md}},
            "sampleMarkdown",
            {"title": title, "text": md},
        )

    async def push(self, conn: Any, inbound: InboundMsg, content: str) -> SendResult:
        md = downgrade_for_dingtalk(content)
        return await push_chunked(lambda c: self.send_markdown(conn, inbound, c), md, self.caps.max_message_len)

    async def edit_message(self, conn: Any, message_id: str, text: str) -> SendResult:
        return SendResult.fail("bad_format", "钉钉不支持编辑消息")

    async def send_placeholder(self, conn: Any, inbound: InboundMsg, text: str) -> SendResult:
        try:
            token = await self._access_token(conn.app_id, self._app_secret(conn))
            r = await self._robot_send(token, conn, inbound, "sampleText", {"content": text})
            if r.success:
                return r
        except Exception:  # noqa: BLE001
            logger.debug("[dingtalk] 机器人占位发送失败，回退 webhook", exc_info=True)
        return await self.send_text(conn, inbound, text)

    def _recall_url_body(self, conn: Any, inbound: InboundMsg, message_id: str) -> Optional[tuple]:
        body: Dict[str, Any] = {"robotCode": conn.app_id, "processQueryKeys": [message_id]}
        if inbound.chat_type == "group":
            conv_id = inbound.external_conversation_id or (inbound.raw or {}).get("dingtalk_conversation_id") or ""
            if not conv_id:
                return None
            body["openConversationId"] = conv_id
            return f"{DINGTALK_API_BASE}/v1.0/robot/groupMessages/recall", body
        return f"{DINGTALK_API_BASE}/v1.0/robot/otoMessages/batchRecall", body

    async def recall_message(self, conn: Any, inbound: InboundMsg, message_id: str) -> SendResult:
        if not message_id:
            return SendResult.fail("bad_format", "缺少 processQueryKey")
        target = self._recall_url_body(conn, inbound, message_id)
        if target is None:
            return SendResult.fail("bad_format", "缺少 openConversationId")
        url, body = target
        try:
            token = await self._access_token(conn.app_id, self._app_secret(conn))
            status, data = await http_json("POST", url, headers={"x-acs-dingtalk-access-token": token}, json=body)
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", str(exc))
        if status == 200:
            return SendResult.ok(message_id)
        return SendResult.fail("unknown", f"撤回失败: {status} {str(data)[:200]}")

    async def push_file(
        self, conn: Any, inbound: InboundMsg, content: bytes, filename: str, mime_type: str
    ) -> SendResult:
        secret = self._app_secret(conn)
        if not conn.app_id or not secret:
            return SendResult.fail("forbidden", "缺少 AppKey / AppSecret")
        try:
            token = await self._access_token(conn.app_id, secret)
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", str(exc))
        is_image = (mime_type or "").startswith("image/")
        media_id = await self._upload_media(token, content, filename, "image" if is_image else "file")
        if isinstance(media_id, SendResult):
            return media_id
        if is_image:
            msg_key, msg_param = "sampleImageMsg", {"photoURL": media_id}
        else:
            ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower() or "file"
            msg_key, msg_param = "sampleFile", {"mediaId": media_id, "fileName": filename, "fileType": ext}
        return await self._robot_send(token, conn, inbound, msg_key, msg_param)

    async def _upload_media(self, token: str, content: bytes, filename: str, media_type: str):
        try:
            _, data = await http_json(
                "POST",
                f"https://oapi.dingtalk.com/media/upload?access_token={token}&type={media_type}",
                timeout=60,
                files={"media": (filename, content)},
            )
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", f"媒体上传失败: {exc}")
        media_id = data.get("media_id")
        if data.get("errcode", 0) != 0 or not media_id:
            return SendResult.fail("unknown", f"媒体上传失败: errcode={data.get('errcode')} {data.get('errmsg')}")
        return media_id

    async def _robot_send(
        self, token: str, conn: Any, inbound: InboundMsg, msg_key: str, msg_param: Dict[str, Any]
    ) -> SendResult:
        body: Dict[str, Any] = {
            "robotCode": conn.app_id,
            "msgKey": msg_key,
            "msgParam": json.dumps(msg_param, ensure_ascii=False),
        }
        conv_id = inbound.external_conversation_id or (inbound.raw or {}).get("dingtalk_conversation_id") or ""
        if inbound.chat_type == "group":
            if not conv_id:
                return SendResult.fail("bad_format", "缺少 openConversationId")
            url = f"{DINGTALK_API_BASE}/v1.0/robot/groupMessages/send"
            body["openConversationId"] = conv_id
        elif inbound.sender_id:
            url = f"{DINGTALK_API_BASE}/v1.0/robot/oToMessages/batchSend"
            body["userIds"] = [inbound.sender_id]
        else:
            if not conv_id:
                return SendResult.fail("bad_format", "缺少接收人 staffId / openConversationId")
            url = f"{DINGTALK_API_BASE}/v1.0/robot/privateChatMessages/send"
            body["openConversationId"] = conv_id
        try:
            status, data = await http_json(
                "POST", url, timeout=30, headers={"x-acs-dingtalk-access-token": token}, json=body
            )
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", str(exc))
        key = data.get("processQueryKey") or data.get("processQueryKeys")
        if status == 200 and key:
            if isinstance(key, list):
                key = key[0] if key else None
            return SendResult.ok(key if isinstance(key, str) else None)
        kind = "forbidden" if status == 403 else "unknown"
        return SendResult.fail(kind, f"机器人消息发送失败: {data.get('code') or status} {str(data)[:200]}")

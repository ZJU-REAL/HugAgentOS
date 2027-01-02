"""Lark delivery behavior."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

import httpx
from core.foundation.config.settings import settings
from core.foundation.infra.network.outbound_http import tls_context
from integrations.channels.adapters._common import http_json, push_chunked
from integrations.channels.protocol import InboundMsg, SendResult

logger = logging.getLogger(__name__)
_KNOWN_FILE_TYPES = {"opus", "mp4", "pdf", "doc", "xls", "ppt"}


class LarkDelivery:
    def _chat_id(self, inbound: InboundMsg) -> str:
        return (inbound.raw or {}).get("lark_chat_id") or inbound.external_conversation_id

    async def _im_call(
        self,
        conn: Any,
        method: str,
        path: str,
        *,
        payload: Optional[Dict[str, Any]] = None,
        ok_id: Optional[str] = None,
    ) -> SendResult:
        try:
            headers = await self._auth_headers(conn)
            _, data = await http_json(
                method,
                f"{settings.channels.lark_api_base}{path}",
                headers=headers,
                json=payload,
            )
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", str(exc))
        if data.get("code") == 0:
            return SendResult.ok(
                ok_id if ok_id is not None else (data.get("data") or {}).get("message_id")
            )
        code = data.get("code")
        kind = (
            "rate_limited"
            if code in (99991400, 99991401)
            else "forbidden" if code in (230002, 230013) else "unknown"
        )
        return SendResult.fail(kind, f"code={code} msg={data.get('msg')}")

    async def _post_message(
        self, conn: Any, chat_id: str, msg_type: str, content: Dict[str, Any]
    ) -> SendResult:
        if not chat_id:
            return SendResult.fail("bad_format", "缺少 chat_id")
        return await self._im_call(
            conn,
            "POST",
            "/open-apis/im/v1/messages?receive_id_type=chat_id",
            payload={
                "receive_id": chat_id,
                "msg_type": msg_type,
                "content": json.dumps(content, ensure_ascii=False),
            },
        )

    async def send_text(self, conn: Any, inbound: InboundMsg, text: str) -> SendResult:
        return await self._post_message(conn, self._chat_id(inbound), "text", {"text": text})

    async def push(self, conn: Any, inbound: InboundMsg, content: str) -> SendResult:
        return await push_chunked(
            lambda c: self.send_text(conn, inbound, c),
            content,
            self.caps.max_message_len,
            collect_continuations=True,
        )

    async def edit_message(self, conn: Any, message_id: str, text: str) -> SendResult:
        if not message_id:
            return SendResult.fail("bad_format", "缺少 message_id")
        return await self._im_call(
            conn,
            "PUT",
            f"/open-apis/im/v1/messages/{message_id}",
            payload={"msg_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False)},
            ok_id=message_id,
        )

    async def recall_message(self, conn: Any, inbound: InboundMsg, message_id: str) -> SendResult:
        if not message_id:
            return SendResult.fail("bad_format", "缺少 message_id")
        return await self._im_call(
            conn, "DELETE", f"/open-apis/im/v1/messages/{message_id}", ok_id=message_id
        )

    async def download_resource(
        self, conn: Any, inbound: InboundMsg, attachment: Dict[str, Any]
    ) -> Optional[bytes]:
        msg_id = (inbound.raw or {}).get("lark_message_id") or inbound.message_id
        key = attachment.get("key")
        res_type = "image" if attachment.get("kind") == "image" else "file"
        if not msg_id or not key:
            return None
        try:
            headers = await self._auth_headers(conn)
            url = f"{settings.channels.lark_api_base}/open-apis/im/v1/messages/{msg_id}/resources/{key}?type={res_type}"
            async with httpx.AsyncClient(timeout=30, verify=tls_context()) as client:
                resp = await client.get(url, headers=headers)
            if resp.status_code == 200 and not resp.headers.get("content-type", "").startswith(
                "application/json"
            ):
                return resp.content
            logger.warning(
                "[lark] 资源下载失败 msg=%s key=%s body=%s", msg_id, key, resp.text[:200]
            )
        except Exception:  # noqa: BLE001
            logger.exception("[lark] 资源下载异常 msg=%s key=%s", msg_id, key)
        return None

    async def push_file(
        self, conn: Any, inbound: InboundMsg, content: bytes, filename: str, mime_type: str
    ) -> SendResult:
        chat_id = self._chat_id(inbound)
        if not chat_id:
            return SendResult.fail("bad_format", "缺少 chat_id")
        try:
            headers = await self._auth_headers(conn)
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", str(exc))

        try:
            if (mime_type or "").startswith("image/"):
                kind = "image"
                key = await self._upload(
                    headers, kind, {"image_type": "message"}, ("img.png", content), timeout=30
                )
            else:
                kind = "file"
                ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
                file_type = ext if ext in _KNOWN_FILE_TYPES else "stream"
                data = {"file_type": file_type, "file_name": filename}
                key = await self._upload(headers, kind, data, (filename, content), timeout=60)
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", f"上传失败: {exc}")
        if not key:
            return SendResult.fail("unknown", "未拿到资源 key")
        return await self._post_message(conn, chat_id, kind, {f"{kind}_key": key})

    async def _upload(
        self, headers: Dict[str, str], kind: str, data: Dict[str, str], file: tuple, *, timeout: int
    ) -> Optional[str]:
        _, body = await http_json(
            "POST",
            f"{settings.channels.lark_api_base}/open-apis/im/v1/{kind}s",
            timeout=timeout,
            headers=headers,
            data=data,
            files={kind: file},
        )
        return (body.get("data") or {}).get(f"{kind}_key") if body.get("code") == 0 else None

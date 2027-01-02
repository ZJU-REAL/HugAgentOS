"""WeCom (Enterprise WeChat) inbound channel adapter (self-built app + webhook)."""

from __future__ import annotations

import base64
import hashlib
import logging
import struct
import xml.etree.ElementTree as ET
from typing import Any, Dict, Optional

import httpx
from core.foundation.infra.network.outbound_http import tls_context
from integrations.channels.adapters._common import (
    aes_cbc_pkcs7_decrypt,
    cached_token,
    decrypt_config_field,
    http_json,
    push_chunked,
)
from integrations.channels.protocol import ChannelCaps, InboundMsg, SendResult

logger = logging.getLogger(__name__)

WECOM_API_BASE = "https://qyapi.weixin.qq.com"
_MEDIA_EXT = {"file": "bin", "voice": "amr", "video": "mp4"}


class WeComAdapter:
    caps = ChannelCaps(
        channel_type="wecom",
        max_message_len=2000,
        supports_markdown=False,
        supports_long_conn=False,
        bind_mode="credentials",
        credential_fields=("app_id", "app_secret", "agent_id", "token", "aes_key"),
    )

    _token_cache: Dict[str, tuple] = {}

    @staticmethod
    def _aes_key(conn: Any) -> bytes:
        raw = decrypt_config_field(conn, "aes_key")
        return base64.b64decode(raw + "=") if raw else b""

    async def _access_token(self, conn: Any) -> str:
        corpid, secret = conn.app_id, decrypt_config_field(conn, "app_secret")

        async def _fetch() -> tuple[str, int]:
            _, data = await http_json(
                "GET",
                f"{WECOM_API_BASE}/cgi-bin/gettoken?corpid={corpid}&corpsecret={secret}",
                timeout=10,
            )
            token = data.get("access_token")
            if not token:
                raise RuntimeError(f"企业微信 access_token 获取失败: {data}")
            return token, int(data.get("expires_in", 7000))

        return await cached_token(self._token_cache, corpid, secret, _fetch)

    async def validate_credentials(self, conn: Any) -> Dict[str, Any]:
        if not conn.app_id or not decrypt_config_field(conn, "app_secret"):
            raise RuntimeError("缺少 CorpID / Secret")
        await self._access_token(conn)
        return {"app_id": conn.app_id}

    def _aes_decrypt(self, conn: Any, encrypt_b64: str) -> str:
        key = self._aes_key(conn)
        if not key:
            raise RuntimeError("缺少 EncodingAESKey")
        plain = aes_cbc_pkcs7_decrypt(key, key[:16], base64.b64decode(encrypt_b64))
        msg_len = struct.unpack(">I", plain[16:20])[0]
        return plain[20 : 20 + msg_len].decode("utf-8")

    @staticmethod
    def _signature(token: str, timestamp: str, nonce: str, encrypt: str) -> str:
        return hashlib.sha1(
            "".join(sorted([token, timestamp, nonce, encrypt])).encode("utf-8")
        ).hexdigest()

    def verify_webhook(self, conn: Any, headers: Dict[str, str], body: bytes) -> bool:
        sig = headers.get("msg_signature") or ""
        if not sig:
            return False
        return (
            self._signature(
                decrypt_config_field(conn, "token"),
                headers.get("timestamp") or "",
                headers.get("nonce") or "",
                headers.get("_encrypt") or "",
            )
            == sig
        )

    def decrypt_webhook(
        self, conn: Any, body: bytes, headers: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        try:
            encrypt = (ET.fromstring(body.decode("utf-8")).findtext("Encrypt") or "").strip()
        except Exception:  # noqa: BLE001
            return {}
        if headers is not None and encrypt:
            headers["_encrypt"] = encrypt
        if not encrypt:
            return {}
        try:
            return self._xml_to_dict(self._aes_decrypt(conn, encrypt))
        except Exception:  # noqa: BLE001
            logger.exception("[wecom] 消息解密失败 channel_id=%s", conn.channel_id)
            return {}

    def verify_url(self, conn: Any, params: Dict[str, str]) -> str:
        echostr = params.get("echostr") or ""
        if not echostr or self._signature(
            decrypt_config_field(conn, "token"),
            params.get("timestamp") or "",
            params.get("nonce") or "",
            echostr,
        ) != (params.get("msg_signature") or ""):
            raise ValueError("企业微信 URL 校验签名不匹配")
        return self._aes_decrypt(conn, echostr)

    @staticmethod
    def _xml_to_dict(xml_text: str) -> Dict[str, Any]:
        try:
            root = ET.fromstring(xml_text)
        except Exception:  # noqa: BLE001
            return {}
        return {child.tag: (child.text or "") for child in root}

    def parse_inbound(self, conn: Any, payload: Dict[str, Any]) -> Optional[InboundMsg]:
        msgtype = payload.get("MsgType")
        if msgtype == "event":
            return None
        text, attachments = "", []
        if msgtype == "text":
            text = (payload.get("Content") or "").strip()
        elif msgtype == "image" and payload.get("MediaId"):
            mid = payload["MediaId"]
            attachments.append({"kind": "image", "key": mid, "name": f"{mid}.jpg"})
        elif msgtype in _MEDIA_EXT and payload.get("MediaId"):
            mid = payload["MediaId"]
            attachments.append({"kind": "file", "key": mid, "name": f"{mid}.{_MEDIA_EXT[msgtype]}"})
        if not text and not attachments:
            return None
        from_user = payload.get("FromUserName") or ""
        chat_id = payload.get("ChatId") or ""
        return InboundMsg(
            channel_id=conn.channel_id,
            channel_type="wecom",
            text=text,
            chat_type="group" if chat_id else "p2p",
            external_conversation_id=chat_id or from_user,
            sender_id=from_user,
            sender_name=from_user,
            message_id=payload.get("MsgId") or "",
            attachments=attachments,
            raw={"wecom_from_user": from_user, "wecom_chat_id": chat_id},
        )

    async def _send_app_message(
        self, conn: Any, inbound: InboundMsg, msgtype: str, body: Dict[str, Any]
    ) -> SendResult:
        try:
            token = await self._access_token(conn)
            from_user = (inbound.raw or {}).get("wecom_from_user") or inbound.sender_id
            chat_id = (inbound.raw or {}).get("wecom_chat_id") or ""
            if chat_id:
                url = f"{WECOM_API_BASE}/cgi-bin/appchat/send?access_token={token}"
                payload = {"chatid": chat_id, "msgtype": msgtype, **body}
            else:
                url = f"{WECOM_API_BASE}/cgi-bin/message/send?access_token={token}"
                agent_id = decrypt_config_field(conn, "agent_id")
                payload = {"touser": from_user, "agentid": agent_id, "msgtype": msgtype, **body}
            _, data = await http_json("POST", url, json=payload)
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", str(exc))
        if data.get("errcode", 0) == 0:
            return SendResult.ok()
        kind = "rate_limited" if data.get("errcode") in (45009, 45047) else "unknown"
        return SendResult.fail(kind, f"errcode={data.get('errcode')} {data.get('errmsg')}")

    async def send_text(self, conn: Any, inbound: InboundMsg, text: str) -> SendResult:
        return await self._send_app_message(conn, inbound, "text", {"text": {"content": text}})

    async def push(self, conn: Any, inbound: InboundMsg, content: str) -> SendResult:
        return await push_chunked(
            lambda c: self.send_text(conn, inbound, c), content, self.caps.max_message_len
        )

    async def edit_message(self, conn: Any, message_id: str, text: str) -> SendResult:
        return SendResult.fail("bad_format", "企业微信不支持编辑消息")

    async def download_resource(
        self, conn: Any, inbound: InboundMsg, attachment: Dict[str, Any]
    ) -> Optional[bytes]:
        media_id = attachment.get("key")
        if not media_id:
            return None
        try:
            token = await self._access_token(conn)
            async with httpx.AsyncClient(timeout=30, verify=tls_context()) as client:
                resp = await client.get(
                    f"{WECOM_API_BASE}/cgi-bin/media/get?access_token={token}&media_id={media_id}"
                )
            if resp.status_code == 200 and not resp.headers.get("content-type", "").startswith(
                "application/json"
            ):
                return resp.content
        except Exception:  # noqa: BLE001
            logger.exception("[wecom] 媒体下载失败 media_id=%s", media_id)
        return None

    async def push_file(
        self, conn: Any, inbound: InboundMsg, content: bytes, filename: str, mime_type: str
    ) -> SendResult:
        mtype = "image" if (mime_type or "").startswith("image/") else "file"
        try:
            token = await self._access_token(conn)
            _, data = await http_json(
                "POST",
                f"{WECOM_API_BASE}/cgi-bin/media/upload?access_token={token}&type={mtype}",
                timeout=60,
                files={"media": (filename, content)},
            )
            media_id = data.get("media_id")
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", f"媒体上传失败: {exc}")
        if not media_id:
            return SendResult.fail("unknown", "未拿到 media_id")
        return await self._send_app_message(conn, inbound, mtype, {mtype: {"media_id": media_id}})

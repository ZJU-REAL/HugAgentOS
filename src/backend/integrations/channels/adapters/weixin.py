"""WeChat (WeixinClawBot / Tencent official iLink Bot API) inbound channel adapter."""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import random
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote

import httpx
from integrations.channels.adapters._common import decrypt_config_field, http_json, push_chunked
from integrations.channels.protocol import ChannelCaps, InboundMsg, SendResult

logger = logging.getLogger(__name__)

ILINK_BASE = "https://ilinkai.weixin.qq.com"
_CHANNEL_VERSION = "2.4.6"
_ILINK_APP_ID = "bot"
_ILINK_BOT_AGENT = "OpenClaw"
_MSG_TYPE_TEXT = 1
_MSG_TYPE_BOT = 2
_MSG_STATE_FINISH = 2
_ITEM_TYPE_IMAGE = 2
_ITEM_TYPE_FILE = 4
_UPLOAD_MEDIA_IMAGE = 1
_UPLOAD_MEDIA_FILE = 3
_CDN_BASE = "https://novac2c.cdn.weixin.qq.com/c2c"


def _client_version(ver: str) -> int:
    parts = (ver.split(".") + ["0", "0", "0"])[:3]
    major, minor, patch = (int(p) if p.isdigit() else 0 for p in parts)
    return (major & 0xFF) << 16 | (minor & 0xFF) << 8 | (patch & 0xFF)


_ILINK_APP_CLIENT_VERSION = _client_version(_CHANNEL_VERSION)


def _uin_header() -> str:
    return base64.b64encode(str(random.getrandbits(32)).encode()).decode()


def _client_id() -> str:
    return f"openclaw-weixin:{int(time.time() * 1000)}-{random.getrandbits(32):08x}"


def _aes_ecb_encrypt(plaintext: bytes, key: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.padding import PKCS7

    padder = PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def _render_qr_png_b64(text: str) -> str:
    import io
    import qrcode

    buf = io.BytesIO()
    qrcode.make(text).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _bind_headers(bot_token: Optional[str] = None) -> Dict[str, str]:
    h = {
        "Content-Type": "application/json",
        "AuthorizationType": "ilink_bot_token",
        "X-WECHAT-UIN": _uin_header(),
        "iLink-App-Id": _ILINK_APP_ID,
        "iLink-App-ClientVersion": str(_ILINK_APP_CLIENT_VERSION),
    }
    if bot_token:
        h["Authorization"] = f"Bearer {bot_token}"
    return h


def _checked_response(resp: httpx.Response, operation: str) -> Dict[str, Any]:
    if not 200 <= resp.status_code < 300:
        raise RuntimeError(f"微信 {operation} 失败 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        raise RuntimeError(f"微信 {operation} 返回无效 JSON") from None
    if not isinstance(data, dict):
        raise RuntimeError(f"微信 {operation} 返回无效数据")
    for field in ("ret", "errcode"):
        if field not in data:
            continue
        code = data[field]
        if isinstance(code, bool) or not isinstance(code, (int, str)):
            raise RuntimeError(f"微信 {operation} 返回无效 {field}")
        try:
            code = int(code)
        except ValueError:
            raise RuntimeError(f"微信 {operation} 返回无效 {field}") from None
        if code != 0:
            raise RuntimeError(f"微信 {operation} 失败 {field}={code}")
    return data


class WeixinAdapter:
    caps = ChannelCaps(
        channel_type="weixin",
        max_message_len=2000,
        supports_markdown=False,
        splits_long_messages=False,
        supports_long_conn=True,
        bind_mode="qr",
        credential_fields=(),
    )

    @staticmethod
    def _bot_token(conn: Any) -> str:
        return decrypt_config_field(conn, "bot_token")

    @staticmethod
    def _baseurl(conn: Any) -> str:
        cfg = conn.config if isinstance(conn.config, dict) else {}
        return (cfg.get("baseurl") or ILINK_BASE).rstrip("/")

    async def validate_credentials(self, conn: Any) -> Dict[str, Any]:
        token = self._bot_token(conn)
        if not token:
            raise RuntimeError("缺少 bot_token（请重新扫码绑定）")
        user_id = (conn.config or {}).get("ilink_user_id")
        if not isinstance(user_id, str) or not user_id.strip():
            return {"app_id": conn.app_id}
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.post(
                    f"{self._baseurl(conn)}/ilink/bot/getconfig",
                    headers=_bind_headers(token),
                    json={"ilink_user_id": user_id, "base_info": {"channel_version": _CHANNEL_VERSION}},
                )
            _checked_response(resp, "凭据校验")
        except httpx.HTTPError as exc:
            raise RuntimeError(f"bot_token 校验失败: {type(exc).__name__}") from None
        return {"app_id": conn.app_id}

    def verify_webhook(self, conn: Any, headers: Dict[str, str], body: bytes) -> bool:
        return True

    @staticmethod
    async def start_qr_bind() -> Dict[str, Any]:
        _, data = await http_json(
            "GET", f"{ILINK_BASE}/ilink/bot/get_bot_qrcode", headers=_bind_headers(), params={"bot_type": 3}
        )
        if not data.get("qrcode"):
            raise RuntimeError(f"获取微信登录二维码失败: {data}")
        raw_img = data.get("qrcode_img_content") or ""
        img_b64 = _render_qr_png_b64(raw_img) if raw_img.startswith("http") else raw_img
        return {"qrcode": data["qrcode"], "qrcode_img_content": img_b64}

    @staticmethod
    async def poll_qr_status(qrcode: str) -> Dict[str, Any]:
        try:
            _, data = await http_json(
                "GET",
                f"{ILINK_BASE}/ilink/bot/get_qrcode_status",
                timeout=35,
                headers=_bind_headers(),
                params={"qrcode": qrcode},
            )
        except httpx.TimeoutException:
            return {"status": "waiting"}
        data = data or {}
        status = data.get("status")
        data["status"] = {"wait": "waiting", "scaned": "scanned"}.get(status, status)
        return data

    def parse_inbound(self, conn: Any, payload: Dict[str, Any]) -> Optional[InboundMsg]:
        if int(payload.get("message_type") or 0) != _MSG_TYPE_TEXT:
            return None
        text = "".join(
            item["text_item"].get("text", "")
            for item in (payload.get("item_list") or [])
            if isinstance(item, dict) and item.get("text_item")
        ).strip()
        if not text:
            return None
        from_user = payload.get("from_user_id") or ""
        return InboundMsg(
            channel_id=conn.channel_id,
            channel_type="weixin",
            text=text,
            chat_type="p2p",
            external_conversation_id=from_user,
            sender_id=from_user,
            sender_name=from_user.split("@")[0] if from_user else "",
            message_id=payload.get("context_token", "")[:64],
            attachments=[],
            raw={"weixin_to_user_id": from_user, "weixin_context_token": payload.get("context_token", "")},
        )

    @staticmethod
    def _target(inbound: InboundMsg) -> tuple:
        raw = inbound.raw or {}
        return raw.get("weixin_to_user_id") or inbound.external_conversation_id, raw.get("weixin_context_token") or ""

    async def _send_items(self, conn: Any, inbound: InboundMsg, item_list: List[Dict[str, Any]]) -> SendResult:
        token = self._bot_token(conn)
        to_user, context_token = self._target(inbound)
        if not to_user:
            return SendResult.fail("bad_format", "缺少 to_user_id")
        body = {
            "msg": {
                "from_user_id": "",
                "to_user_id": to_user,
                "client_id": _client_id(),
                "message_type": _MSG_TYPE_BOT,
                "message_state": _MSG_STATE_FINISH,
                "context_token": context_token,
                "item_list": item_list,
            },
            "base_info": {"channel_version": _CHANNEL_VERSION, "bot_agent": _ILINK_BOT_AGENT},
        }
        try:
            _, data = await http_json(
                "POST", f"{self._baseurl(conn)}/ilink/bot/sendmessage", headers=_bind_headers(token), json=body
            )
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", str(exc))
        if data.get("ret", 0) == 0:
            return SendResult.ok()
        return SendResult.fail("unknown", f"ret={data.get('ret')} {data.get('err_msg') or data}")

    async def _send(self, conn: Any, inbound: InboundMsg, text: str) -> SendResult:
        return await self._send_items(conn, inbound, [{"type": _MSG_TYPE_TEXT, "text_item": {"text": text}}])

    async def send_text(self, conn: Any, inbound: InboundMsg, text: str) -> SendResult:
        return await self._send(conn, inbound, text)

    async def push(self, conn: Any, inbound: InboundMsg, content: str) -> SendResult:
        return await push_chunked(lambda c: self.send_text(conn, inbound, c), content, self.caps.max_message_len)

    async def edit_message(self, conn: Any, message_id: str, text: str) -> SendResult:
        return SendResult.fail("bad_format", "微信不支持编辑消息")

    async def push_file(
        self, conn: Any, inbound: InboundMsg, content: bytes, filename: str, mime_type: str
    ) -> SendResult:
        token = self._bot_token(conn)
        if not token:
            return SendResult.fail("forbidden", "缺少 bot_token（请重新扫码绑定）")
        to_user, _ = self._target(inbound)
        if not to_user:
            return SendResult.fail("bad_format", "缺少 to_user_id")

        is_image = (mime_type or "").startswith("image/")
        aeskey, filekey = os.urandom(16), os.urandom(16).hex()
        ciphertext = _aes_ecb_encrypt(content, aeskey)
        upload_req = {
            "filekey": filekey,
            "media_type": _UPLOAD_MEDIA_IMAGE if is_image else _UPLOAD_MEDIA_FILE,
            "to_user_id": to_user,
            "rawsize": len(content),
            "rawfilemd5": hashlib.md5(content, usedforsecurity=False).hexdigest(),
            "filesize": len(ciphertext),
            "no_need_thumb": True,
            "aeskey": aeskey.hex(),
            "base_info": {"channel_version": _CHANNEL_VERSION, "bot_agent": _ILINK_BOT_AGENT},
        }
        try:
            _, updata = await http_json(
                "POST",
                f"{self._baseurl(conn)}/ilink/bot/getuploadurl",
                timeout=30,
                headers=_bind_headers(token),
                json=upload_req,
            )
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", f"getuploadurl 失败: {exc}")
        upload_url = (updata.get("upload_full_url") or "").strip()
        if not upload_url:
            upload_param = updata.get("upload_param") or ""
            if not upload_param:
                return SendResult.fail("unknown", f"getuploadurl 未返回上传地址: ret={updata.get('ret')} {str(updata)[:200]}")
            upload_url = f"{_CDN_BASE}/upload?encrypted_query_param={quote(upload_param)}&filekey={quote(filekey)}"

        try:
            async with httpx.AsyncClient(timeout=120, follow_redirects=True) as client:
                cdn_resp = await client.post(
                    upload_url, content=ciphertext, headers={"Content-Type": "application/octet-stream"}
                )
        except Exception as exc:  # noqa: BLE001
            return SendResult.fail("transient", f"CDN 上传失败: {exc}")
        download_param = cdn_resp.headers.get("x-encrypted-param")
        if cdn_resp.status_code != 200 or not download_param:
            err = cdn_resp.headers.get("x-error-message") or cdn_resp.text[:200]
            return SendResult.fail("unknown", f"CDN 上传失败 HTTP {cdn_resp.status_code}: {err}")

        media = {
            "encrypt_query_param": download_param,
            "aes_key": base64.b64encode(aeskey.hex().encode()).decode(),
            "encrypt_type": 1,
        }
        item = (
            {"type": _ITEM_TYPE_IMAGE, "image_item": {"media": media, "mid_size": len(ciphertext)}}
            if is_image
            else {"type": _ITEM_TYPE_FILE, "file_item": {"media": media, "file_name": filename, "len": str(len(content))}}
        )
        return await self._send_items(conn, inbound, [item])

    def make_ws_client(self, conn: Any, on_message: Callable[[InboundMsg], None]) -> Any:
        token = self._bot_token(conn)
        if not token:
            raise RuntimeError("缺少 bot_token，长轮询不可用")
        return _ILinkPoller(self, conn, token, self._baseurl(conn), on_message)


class _ILinkPoller:
    """iLink getupdates blocking long poller."""

    def __init__(
        self, adapter: WeixinAdapter, conn: Any, bot_token: str, baseurl: str, on_message: Callable[[InboundMsg], None]
    ):
        self._adapter = adapter
        self._conn = conn
        self._token = bot_token
        self._baseurl = baseurl
        self._on_message = on_message
        self._stopped = threading.Event()
        self._buf = ""
        self._on_connected: Optional[Callable[[], None]] = None

    def set_status_handler(self, on_connected: Callable[[], None]) -> None:
        self._on_connected = on_connected

    def start(self) -> None:
        with httpx.Client(timeout=45) as client:
            while not self._stopped.is_set():
                try:
                    resp = client.post(
                        f"{self._baseurl}/ilink/bot/getupdates",
                        headers=_bind_headers(self._token),
                        json={"get_updates_buf": self._buf, "base_info": {"channel_version": _CHANNEL_VERSION}},
                    )
                    data = _checked_response(resp, "收信")
                except httpx.HTTPError as exc:
                    raise RuntimeError(f"微信收信网络错误: {type(exc).__name__}") from None
                if self._stopped.is_set():
                    break
                if self._on_connected is not None:
                    self._on_connected()
                self._buf = data.get("get_updates_buf", self._buf) or self._buf
                for msg in data.get("msgs") or []:
                    try:
                        inbound = self._adapter.parse_inbound(self._conn, msg)
                        if inbound is not None:
                            self._on_message(inbound)
                    except Exception:  # noqa: BLE001
                        logger.exception("[weixin] 长轮询消息处理失败 channel_id=%s", self._conn.channel_id)

    def stop(self) -> None:
        self._stopped.set()

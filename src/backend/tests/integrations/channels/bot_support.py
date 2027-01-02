"""Shared test helpers for inbound channel bot unit tests."""

import asyncio
import base64
import hashlib
import json
import re
from types import SimpleNamespace

import core.runs.events.subscription as subscription
import httpx
import pytest
from core.foundation.auth.capabilities import resolve_capabilities
from core.foundation.auth.constants import BOOL_CAPABILITY_DEFAULTS
from core.foundation.db.models import UserShadow
from core.foundation.infra.exceptions import AccessDeniedError, BadRequestError
from integrations.channels import (
    inbound,
    inbound_attachments,
    inbound_delivery,
    inbound_sessions,
    inbound_state,
    service as channel_service,
)
from integrations.channels.adapters.dingtalk import DingTalkAdapter
from integrations.channels.adapters.lark import LarkAdapter
from integrations.channels.protocol import HistoryItem, InboundMsg, SendResult
from integrations.channels.repository import ChannelConnectionRepository
from httpx import _client
from integrations.channels.service import _clean_scope, bot_to_dict
from tests.db_support import share_factory


def _share_sessions(monkeypatch, db):
    """Steps that run through run_in_session open their sessions on the test's database."""
    from sqlalchemy.orm import sessionmaker

    share_factory(monkeypatch, sessionmaker(bind=db.get_bind()))


def _mk_user(db, uid="u1", meta=None):
    db.add(UserShadow(user_id=uid, username=uid, extra_data=meta or {}))
    db.commit()


class _FakeConn:
    channel_id = "chan_lark"
    channel_type = "lark"
    app_id = "cli_z"
    config = {}


class _FakeDTConn:
    channel_id = "chan_dt"
    channel_type = "dingtalk"
    app_id = "dingkey"
    config = {}


class _FakeWXConn:
    channel_id = "chan_wx"
    channel_type = "weixin"
    app_id = "wx_abc"
    config = {}


def _dws_conn(owner="u"):
    return SimpleNamespace(owner_user_id=owner, config={}, app_id="k", channel_id="c")


def _mk_conn(db, owner="u_o", scope=None):
    _mk_user(db, owner, meta={"can_create_channel_bot": True})
    return ChannelConnectionRepository(db).create({
        "channel_id": "chan_in", "owner_user_id": owner, "channel_type": "lark",
        "app_id": "cli_in", "config": {}, "status": "connected", "resource_scope": scope,
    })


def _inbound(conv_id, chat_type, text="hi", mid="m1", *, sender_name=None, attachments=None, raw=None):
    msg = InboundMsg(
        channel_id="chan_in", channel_type="lark", text=text, chat_type=chat_type,
        external_conversation_id=conv_id, sender_id="ou_x", message_id=mid,
    )
    if sender_name is not None:
        msg.sender_name = sender_name
    if attachments is not None:
        msg.attachments = attachments
    if raw is not None:
        msg.raw = raw
    return msg


def _dt_msg(
    conv_id="cid",
    chat_type="p2p",
    *,
    channel_id="c",
    channel_type="dingtalk",
    text="",
    sender_id="",
    message_id="",
    raw=None,
):
    return InboundMsg(
        channel_id=channel_id,
        channel_type=channel_type,
        text=text,
        chat_type=chat_type,
        external_conversation_id=conv_id,
        sender_id=sender_id,
        message_id=message_id,
        raw=raw or {},
    )


def _lark_event(message: dict, sender_open_id: str | None = "ou_a") -> dict:
    sender = {"sender_id": {"open_id": sender_open_id}} if sender_open_id else {}
    return {"header": {"event_type": "im.message.receive_v1"}, "event": {"message": message, "sender": sender}}


def _mk_group_session(db, monkeypatch, conv_id="oc_g1", mid="m1"):
    _share_sessions(monkeypatch, db)
    conn = _mk_conn(db)
    msg = _inbound(conv_id, "group", mid=mid)
    session = inbound_sessions.find_or_create_session(db, conn, msg)
    return conn, msg, session


def _wecom_conn(token="tk", aes_key_b64=None):
    """Build a fake conn with real Fernet-encrypted credentials."""
    from core.foundation.infra.crypto import encrypt_secret

    return SimpleNamespace(
        channel_id="chan_wc",
        channel_type="wecom",
        app_id="corp1",
        config={
            "app_secret_enc": encrypt_secret("sec"),
            "agent_id_enc": encrypt_secret("1000002"),
            "token_enc": encrypt_secret(token),
            "aes_key_enc": encrypt_secret(aes_key_b64),
        },
    )


def _wecom_encrypt(key32: bytes, msg: str, receiveid: str = "corp1") -> str:
    import struct
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    body = msg.encode("utf-8")
    plain = b"0123456789abcdef" + struct.pack(">I", len(body)) + body + receiveid.encode()
    pad = 16 - (len(plain) % 16)
    plain += bytes([pad]) * pad
    enc = Cipher(algorithms.AES(key32), modes.CBC(key32[:16])).encryptor()
    return base64.b64encode(enc.update(plain) + enc.finalize()).decode()


def _reg_channel_tool(user_id, chat_id):
    """从原生工具列表取出附件工具函数。"""
    from core.agent.assembly.tools.definitions import ToolAssembly
    from integrations.channels.tools.attachment import register_channel_attachment

    tc = ToolAssembly()
    register_channel_attachment(tc, user_id=user_id, chat_id=chat_id)
    return next(tool for tool in tc if tool.name == "channel_read_attachment")._func


def _tool_json(resp):
    block = resp.content[0]
    text = block["text"] if isinstance(block, dict) else getattr(block, "text")
    return json.loads(text)


class _FakeDeliveryAdapter:
    """Configurable delivery adapter recording edit / recall / send_markdown / send_text."""

    class caps:
        supports_markdown = True
        max_message_len = 4000

    def __init__(self, *, with_recall: bool = True):
        self.calls = {"edited": 0, "recalled": [], "md": [], "sent": []}
        if not with_recall:
            self.recall_message = None  # type: ignore[assignment]

    @staticmethod
    def prepare_markdown(text):
        return text

    async def edit_message(self, conn, mid, text):
        self.calls["edited"] += 1
        return SendResult.fail("bad_format", "不支持")

    async def recall_message(self, conn, msg, mid):
        self.calls["recalled"].append(mid)
        return SendResult.ok(mid)

    async def send_markdown(self, conn, msg, text):
        self.calls["md"].append(text)
        return SendResult.ok()

    async def send_text(self, conn, msg, text):
        self.calls["sent"].append(text)
        return SendResult.ok()


class _HistAdapter:
    """带 fetch_history 的假 adapter；记录每次调用的 since_ms 以验证增量。"""

    def __init__(self, batches):
        self.batches = list(batches)
        self.calls = []

    async def fetch_history(self, conn, conversation_id, *, since_ms, limit, newest_first=False):
        self.calls.append({
            "conv": conversation_id, "since_ms": since_ms,
            "limit": limit, "newest_first": newest_first,
        })
        return self.batches.pop(0) if self.batches else []


def _hist(mid, text, ts_ms, name="群友", attachments=None):
    return HistoryItem(
        message_id=mid, sender_name=name, text=text, ts_ms=ts_ms,
        attachments=attachments or [], raw={"lark_message_id": mid},
    )


def mock_http(monkeypatch, handler):
    """Serve every ``httpx.AsyncClient`` from ``handler``; returns the recorded requests."""
    calls = []

    def record(request):
        calls.append(request)
        return handler(request)

    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: _client.AsyncClient(transport=httpx.MockTransport(record), **kw),
    )
    return calls


__all__ = [
    "AccessDeniedError", "BOOL_CAPABILITY_DEFAULTS", "BadRequestError",
    "ChannelConnectionRepository", "DingTalkAdapter", "InboundMsg", "LarkAdapter",
    "SendResult", "_FakeConn", "_FakeDTConn", "_FakeDeliveryAdapter", "_FakeWXConn",
    "_HistAdapter", "_clean_scope", "_dt_msg", "_dws_conn", "_hist", "_inbound",
    "_lark_event", "_mk_conn", "_mk_group_session", "_mk_user", "_reg_channel_tool",
    "_share_sessions", "_tool_json", "_wecom_conn", "_wecom_encrypt", "asyncio",
    "base64", "bot_to_dict", "channel_service", "hashlib", "inbound",
    "inbound_attachments", "inbound_delivery", "inbound_sessions", "inbound_state",
    "json", "mock_http", "pytest", "re", "resolve_capabilities", "subscription",
]

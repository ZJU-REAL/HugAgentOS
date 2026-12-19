from integrations.channels.adapters.wecom import WeComAdapter
from integrations.channels.adapters.weixin import WeixinAdapter, _aes_ecb_encrypt, _uin_header
from integrations.channels.inbound_observation import (
    drain_observed as _drain_observed,
    observe_message as _observe_message,
    resolve_addressed as _resolve_addressed,
)
from integrations.channels.inbound_sessions import (
    find_or_create_session as _find_or_create_session,
    load_history as _load_history,
)
from tests.integrations.channels.bot_support import (
    DingTalkAdapter,
    LarkAdapter,
    _FakeConn,
    _FakeWXConn,
    _dt_msg,
    _inbound,
    _lark_event,
    _mk_conn,
    _mk_user,
    _wecom_conn,
    _wecom_encrypt,
    asyncio,
    base64,
    hashlib,
    inbound_delivery,
    json,
    pytest,
    subscription,
)


def _wecom_pair():
    key32 = bytes(range(32))
    aes_key_b64 = base64.b64encode(key32).decode().rstrip("=")
    return key32, _wecom_conn(token="mytoken", aes_key_b64=aes_key_b64)


def test_collect_reply_ignores_thinking_events(monkeypatch):
    events = [
        {"type": "thinking", "delta": "结构化思考,本就不进正文"},
        {"type": "content", "delta": "你好,"},
        {"type": "thinking", "delta": "第二段思考"},
        {"type": "content", "delta": "这是答复"},
        {"type": "meta", "artifacts": [{"file_id": "f1"}]},
    ]

    async def _fake_follow(run_id):
        for ev in events:
            yield ev

    monkeypatch.setattr(subscription, "follow_run", _fake_follow)
    reply, artifacts = asyncio.run(inbound_delivery.collect_reply("run_x"))
    assert reply == "你好,这是答复" and artifacts == [{"file_id": "f1"}]


def test_markdown_derive_title():
    from integrations.channels.markdown import derive_title

    assert derive_title("# 每周产业简报\n正文") == "每周产业简报"
    assert derive_title("**加粗开头** 后续") == "加粗开头 后续"
    assert derive_title("- [官网](https://x.y) 入口") == "官网 入口"
    assert derive_title("\n\n") == "新消息"
    assert len(derive_title("很长" * 40)) == 20


def test_markdown_downgrade_for_dingtalk():
    from integrations.channels.markdown import downgrade_for_dingtalk

    md = "# 标题\n| 姓名 | 部门 |\n| --- | :---: |\n| 张三 | 研发 |\n| 李四 | 市场 |\n- 列表项"
    out = downgrade_for_dingtalk(md)
    assert "# 标题" in out and "- 列表项" in out
    assert "- 姓名: 张三｜部门: 研发" in out and "- 姓名: 李四｜部门: 市场" in out
    assert "|" not in out.replace("｜", "")

    out2 = downgrade_for_dingtalk("```python\nprint('hi')\n| not a table\n```\n尾行")
    assert "```" not in out2 and "print('hi')" in out2 and "| not a table" in out2 and "尾行" in out2
    assert downgrade_for_dingtalk("|a|b|\n|1|2|") == "|a|b|\n|1|2|"
    assert downgrade_for_dingtalk(out) == out


def test_outbound_synthetic_msg_carries_chat_type_and_peer():
    from integrations.channels.outbound import _synthetic_msg

    m = _synthetic_msg("chan_x", "dingtalk", "cidABC", chat_type="p2p", peer_id="staff_9")
    assert m.chat_type == "p2p" and m.sender_id == "staff_9" and m.external_conversation_id == "cidABC"
    assert _synthetic_msg("chan_x", "lark", "oc_1").chat_type == "group"


def test_wecom_signature_pure():
    sig = WeComAdapter._signature("tok", "1700000000", "nonce1", "ENC")
    assert sig == hashlib.sha1("".join(sorted(["tok", "1700000000", "nonce1", "ENC"])).encode()).hexdigest()


def test_wecom_url_verify_roundtrip_and_signature():
    key32, conn = _wecom_pair()
    echostr = _wecom_encrypt(key32, "hello-echo")
    params = {"echostr": echostr, "msg_signature": WeComAdapter._signature("mytoken", "ts", "nc", echostr), "timestamp": "ts", "nonce": "nc"}
    assert WeComAdapter().verify_url(conn, params) == "hello-echo"
    with pytest.raises(ValueError):
        WeComAdapter().verify_url(conn, {**params, "msg_signature": "bad"})


def test_wecom_decrypt_webhook_and_parse_inbound():
    key32, conn = _wecom_pair()
    inner_xml = (
        "<xml><ToUserName><![CDATA[corp1]]></ToUserName><FromUserName><![CDATA[userA]]></FromUserName>"
        "<MsgType><![CDATA[text]]></MsgType><Content><![CDATA[你好]]></Content><MsgId>12345</MsgId></xml>"
    )
    encrypt = _wecom_encrypt(key32, inner_xml)
    headers = {}
    payload = WeComAdapter().decrypt_webhook(conn, f"<xml><Encrypt><![CDATA[{encrypt}]]></Encrypt></xml>".encode(), headers)
    assert payload["Content"] == "你好" and headers["_encrypt"] == encrypt
    msg = WeComAdapter().parse_inbound(conn, payload)
    assert msg.text == "你好" and msg.chat_type == "p2p" and msg.external_conversation_id == "userA"


def test_wecom_edit_message_unsupported():
    assert asyncio.run(WeComAdapter().edit_message(_wecom_conn(aes_key_b64="x"), "mid", "x")).success is False


def test_weixin_parse_inbound_text_and_context_token():
    adapter = WeixinAdapter()
    payload = {
        "from_user_id": "o9cq_xxx@im.wechat", "message_type": 1, "context_token": "CTX-TOKEN-123",
        "item_list": [{"type": 1, "text_item": {"text": "你好微信"}}],
    }
    msg = adapter.parse_inbound(_FakeWXConn(), payload)
    assert msg.text == "你好微信" and msg.chat_type == "p2p" and msg.external_conversation_id == "o9cq_xxx@im.wechat"
    assert msg.raw["weixin_context_token"] == "CTX-TOKEN-123" and msg.raw["weixin_to_user_id"] == "o9cq_xxx@im.wechat"
    assert adapter.parse_inbound(_FakeWXConn(), {"message_type": 2}) is None


def test_weixin_uin_header_is_base64_decimal():
    raw = base64.b64decode(_uin_header()).decode()
    assert raw.isdigit() and 0 <= int(raw) <= 0xFFFFFFFF


def test_weixin_caps_qr_bind_mode():
    assert WeixinAdapter.caps.bind_mode == "qr" and WeixinAdapter.caps.credential_fields == ()


def test_weixin_has_push_file():
    assert callable(getattr(WeixinAdapter(), "push_file", None))


def test_weixin_push_file_requires_token_and_target():
    msg = _dt_msg("o9cq_xxx@im.wechat", "p2p", channel_id="chan_wx", channel_type="weixin")
    r = asyncio.run(WeixinAdapter().push_file(_FakeWXConn(), msg, b"data", "a.docx", "application/x"))
    assert r.success is False and r.error_kind == "forbidden"


def test_weixin_aes_ecb_encrypt_pkcs7():
    key = bytes(range(16))
    ct = _aes_ecb_encrypt(b"hello weixin cdn", key)
    assert len(ct) == 32 and ct != b"hello weixin cdn" and len(_aes_ecb_encrypt(b"", key)) == 16


def test_registry_lists_all_four_channels():
    from integrations.channels.registry import list_adapters

    assert {"lark", "dingtalk", "wecom", "weixin"}.issubset(set(list_adapters()))


def test_caps_bind_mode_defaults():
    assert LarkAdapter.caps.bind_mode == "credentials" and DingTalkAdapter.caps.bind_mode == "credentials"
    assert WeComAdapter.caps.credential_fields == ("app_id", "app_secret", "agent_id", "token", "aes_key")


def test_inbound_history_preserves_tool_calls(db_session):
    from core.chat.service import ChatService

    _mk_user(db_session, uid="owner1")
    cs = ChatService(db_session)
    chat_id = cs.create_session(user_id="owner1", title="渠道会话").chat_id
    cs.add_message(chat_id=chat_id, role="user", content="生成一份周报")
    cs.add_message(
        chat_id=chat_id, role="assistant", content="好的，已生成。",
        tool_calls=[{"tool_name": "word_create", "tool_id": "tc_1", "status": "success",
                     "tool_args": {"title": "周报"}, "tool_result": "已生成 weekly.docx"}],
    )
    history = _load_history(db_session, chat_id, "owner1")
    assert "tool" in [m["role"] for m in history]
    assert "word_create" in json.dumps(history, default=str, ensure_ascii=False)


def test_inbound_history_empty_on_no_access(db_session):
    _mk_user(db_session, uid="owner2")
    assert _load_history(db_session, "chat_does_not_exist", "owner2") == []


def test_lark_parse_extracts_mentions_and_defers_group_decision():
    adapter = LarkAdapter()
    evt = _lark_event({
        "chat_id": "oc_1", "chat_type": "group", "message_id": "om_1", "message_type": "text",
        "content": json.dumps({"text": "@_user_1 帮我看下"}),
        "mentions": [{"key": "@_user_1", "id": {"open_id": "ou_bot"}, "name": "小助手"}],
    })
    m = adapter.parse_inbound(_FakeConn(), evt)
    assert m.mentioned_ids == ["ou_bot"] and m.addressed_to_bot is None
    evt["event"]["message"]["chat_type"] = "p2p"
    assert adapter.parse_inbound(_FakeConn(), evt).addressed_to_bot is True


def test_dingtalk_parse_uses_is_in_at_list():
    adapter = DingTalkAdapter()
    base = {"msgtype": "text", "text": {"content": "hi"}, "conversationType": "2", "conversationId": "cid_1", "msgId": "m1"}
    assert adapter.parse_inbound(_FakeConn(), {**base, "isInAtList": True}).addressed_to_bot is True
    assert adapter.parse_inbound(_FakeConn(), {**base, "isInAtList": False}).addressed_to_bot is False
    assert adapter.parse_inbound(_FakeConn(), base).addressed_to_bot is True
    assert adapter.parse_inbound(_FakeConn(), {**base, "conversationType": "1", "isInAtList": False}).addressed_to_bot is True


def test_resolve_addressed_fails_open(db_session):
    conn, msg = _mk_conn(db_session), _inbound("oc_g1", "group")

    class _NoResolver:
        pass

    class _Boom:
        async def resolve_addressed(self, conn, inbound): raise RuntimeError("bot/v3/info 挂了")

    class _Says:
        def __init__(self, v): self.v = v
        async def resolve_addressed(self, conn, inbound): return self.v

    assert asyncio.run(_resolve_addressed(_NoResolver(), conn, msg)) is True
    assert asyncio.run(_resolve_addressed(_Boom(), conn, msg)) is True
    assert asyncio.run(_resolve_addressed(_Says(False), conn, msg)) is False
    decided = _inbound("oc_g1", "group")
    decided.addressed_to_bot = True
    assert asyncio.run(_resolve_addressed(_Says(False), conn, decided)) is True


def test_observe_buffer_accumulates_caps_and_drains(db_session):
    from integrations.channels.constants import OBSERVE_MAX as _OBSERVE_MAX

    conn = _mk_conn(db_session)
    for i in range(_OBSERVE_MAX + 5):
        _observe_message(db_session, conn, _inbound("oc_g1", "group", text=f"闲聊{i}", mid=f"m{i}", sender_name=f"甲{i}"))

    session = _find_or_create_session(db_session, conn, _inbound("oc_g1", "group"))
    buf = (session.extra_data or {}).get("observed")
    assert len(buf) == _OBSERVE_MAX and buf[0]["t"] == "闲聊5" and buf[0]["n"] == "甲5"
    assert len(_drain_observed(db_session, session)) == _OBSERVE_MAX
    db_session.refresh(session)
    assert (session.extra_data or {}).get("observed") == [] and _drain_observed(db_session, session) == []

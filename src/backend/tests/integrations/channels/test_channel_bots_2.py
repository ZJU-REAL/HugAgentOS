from integrations.channels.inbound_delivery import (
    ChannelRunError,
    collect_reply as _collect_reply,
    deliver_reply as _deliver_reply,
    replace_placeholder as _replace_placeholder,
)
from integrations.channels.markdown import strip_citation_markers
from tests.integrations.channels.bot_support import (
    DingTalkAdapter,
    InboundMsg,
    SendResult,
    _FakeDTConn,
    _FakeDeliveryAdapter,
    _dt_msg,
    asyncio,
    pytest,
    subscription,
)


def test_dingtalk_parse_inbound_group_and_session_webhook():
    payload = {
        "msgtype": "text", "text": {"content": " 汇报一下 "}, "conversationType": "2",
        "conversationId": "cidGROUP", "senderStaffId": "staff_a", "senderNick": "Alice",
        "msgId": "msg_1", "sessionWebhook": "https://oapi.dingtalk.com/robot/send?session=xyz",
    }
    msg = DingTalkAdapter().parse_inbound(_FakeDTConn(), payload)
    assert isinstance(msg, InboundMsg)
    assert msg.text == "汇报一下" and msg.chat_type == "group"
    assert msg.external_conversation_id == "cidGROUP" and msg.sender_name == "Alice"
    assert msg.raw["dingtalk_session_webhook"].endswith("session=xyz")


def test_dingtalk_parse_inbound_p2p_and_skips_non_text():
    adapter = DingTalkAdapter()
    p2p = adapter.parse_inbound(_FakeDTConn(), {
        "msgtype": "text", "text": {"content": "hi"}, "conversationType": "1",
        "conversationId": "cidP2P", "msgId": "m2",
    })
    assert p2p.chat_type == "p2p"
    assert adapter.parse_inbound(_FakeDTConn(), {"msgtype": "picture"}) is None


def test_dingtalk_edit_message_unsupported():
    r = asyncio.run(DingTalkAdapter().edit_message(_FakeDTConn(), "mid", "x"))
    assert r.success is False and r.error_kind == "bad_format"


def test_dingtalk_has_push_file():
    assert callable(getattr(DingTalkAdapter(), "push_file", None))


def test_dingtalk_robot_send_requires_target():
    adapter = DingTalkAdapter()
    for msg in (_dt_msg("", "group", channel_id="chan_dt"), _dt_msg("", "p2p", channel_id="chan_dt")):
        r = asyncio.run(adapter._robot_send("tok", _FakeDTConn(), msg, "sampleFile", {}))
        assert r.success is False and r.error_kind == "bad_format"


def test_dingtalk_caps_supports_markdown():
    assert DingTalkAdapter.caps.supports_markdown is True


def test_dingtalk_send_markdown_via_session_webhook(monkeypatch):
    adapter, captured = DingTalkAdapter(), {}

    async def fake_post(webhook, payload):
        captured.update(webhook=webhook, payload=payload)
        return SendResult.ok()

    monkeypatch.setattr(adapter, "_post_webhook", fake_post)
    msg = _dt_msg("cid1", "p2p", channel_id="chan_dt", raw={"dingtalk_session_webhook": "https://oapi.dingtalk.com/robot/send?s=1"})
    md = "# 日报\n\n| 指标 | 值 |\n| --- | --- |\n| 完成率 | 98% |"
    assert asyncio.run(adapter.send_markdown(_FakeDTConn(), msg, md)).success
    assert captured["payload"]["msgtype"] == "markdown"
    body = captured["payload"]["markdown"]
    assert body["title"] == "日报" and "- 指标: 完成率｜值: 98%" in body["text"] and "| --- |" not in body["text"]


def test_dingtalk_send_markdown_proactive_uses_sample_markdown(monkeypatch):
    adapter, captured = DingTalkAdapter(), {}

    async def fake_token(app_id, secret): return "tok"
    async def fake_robot_send(token, conn, inbound, msg_key, msg_param):
        captured.update(msg_key=msg_key, msg_param=msg_param)
        return SendResult.ok()

    monkeypatch.setattr(adapter, "_access_token", fake_token)
    monkeypatch.setattr(adapter, "_robot_send", fake_robot_send)
    msg = _dt_msg("cidG", "group", channel_id="chan_dt")
    assert asyncio.run(adapter.send_markdown(_FakeDTConn(), msg, "**每日简报**\n- 事项一")).success
    assert captured["msg_key"] == "sampleMarkdown" and captured["msg_param"]["title"] == "每日简报"
    assert "**每日简报**" in captured["msg_param"]["text"]


def test_dingtalk_push_sends_markdown_chunks(monkeypatch):
    adapter, sent = DingTalkAdapter(), []

    async def fake_send_md(conn, inbound, text):
        sent.append(text)
        return SendResult.ok()

    monkeypatch.setattr(adapter, "send_markdown", fake_send_md)
    r = asyncio.run(adapter.push(_FakeDTConn(), _dt_msg("cidG", "group", channel_id="chan_dt"), "## 标题\n正文"))
    assert r.success and sent == ["## 标题\n正文"]


@pytest.mark.parametrize(
    "with_recall,reply_text,placeholder_id,expect_md,expect_recalled",
    [
        (False, "结论如下[ref:internet_search-1]，见上文。", "ph_1", ["结论如下，见上文。"], []),
        (True, "正式回复", "pqk_ph", ["正式回复"], ["pqk_ph"]),
    ],
    ids=["prefers_markdown_and_strips_refs", "recalls_placeholder_when_edit_unsupported"],
)
def test_deliver_reply_markdown_and_recall(with_recall, reply_text, placeholder_id, expect_md, expect_recalled):
    ad = _FakeDeliveryAdapter(with_recall=with_recall)
    asyncio.run(_deliver_reply(ad, object(), _dt_msg(), reply_text, placeholder_id))
    assert ad.calls["md"] == expect_md
    assert ad.calls["recalled"] == expect_recalled
    assert ad.calls["sent"] == []


@pytest.mark.parametrize(
    "token_ok,msg_kwargs,expect_mid,expect_webhook_msgtype",
    [
        (True, {"sender_id": "staff_1"}, "pqk_123", None),
        (False, {"raw": {"dingtalk_session_webhook": "https://oapi.dingtalk.com/robot/send?s=1"}}, None, "text"),
    ],
    ids=["prefers_robot_api", "falls_back_to_webhook"],
)
def test_dingtalk_send_placeholder_paths(monkeypatch, token_ok, msg_kwargs, expect_mid, expect_webhook_msgtype):
    adapter, captured = DingTalkAdapter(), {}

    async def fake_token(app_id, secret):
        if not token_ok:
            raise RuntimeError("no permission")
        return "tok"

    async def fake_robot_send(token, conn, inbound, msg_key, msg_param):
        assert msg_key == "sampleText"
        return SendResult.ok("pqk_123")

    async def fake_post(webhook, payload):
        captured.update(payload=payload)
        return SendResult.ok()

    monkeypatch.setattr(adapter, "_access_token", fake_token)
    monkeypatch.setattr(adapter, "_robot_send", fake_robot_send)
    monkeypatch.setattr(adapter, "_post_webhook", fake_post)
    r = asyncio.run(adapter.send_placeholder(_FakeDTConn(), _dt_msg(**msg_kwargs), "🤔 正在处理"))
    assert r.success and r.message_id == expect_mid
    if expect_webhook_msgtype:
        assert captured["payload"]["msgtype"] == expect_webhook_msgtype


def test_dingtalk_recall_url_selection():
    adapter = DingTalkAdapter()
    url, body = adapter._recall_url_body(_FakeDTConn(), _dt_msg("cidG", "group"), "pqk_1")
    assert url.endswith("/v1.0/robot/groupMessages/recall")
    assert body["openConversationId"] == "cidG" and body["processQueryKeys"] == ["pqk_1"]

    url2, body2 = adapter._recall_url_body(_FakeDTConn(), _dt_msg("cidP", "p2p"), "pqk_2")
    assert url2.endswith("/v1.0/robot/otoMessages/batchRecall") and "openConversationId" not in body2

    orphan = _dt_msg("", "group")
    assert adapter._recall_url_body(_FakeDTConn(), orphan, "pqk_3") is None
    r = asyncio.run(adapter.recall_message(_FakeDTConn(), orphan, ""))
    assert r.success is False and r.error_kind == "bad_format"


@pytest.mark.parametrize(
    "channel_type,conv_id,mid,text,expect_edited,expect_recalled",
    [
        ("dingtalk", "cid", "pqk_ph", "⚠️ 出错了", 1, ["pqk_ph"]),
        ("weixin", "wx-user", None, "⚠️ 处理失败", 0, []),
    ],
    ids=["falls_back_to_recall_and_send", "without_message_id_sends_directly"],
)
def test_replace_placeholder_paths(channel_type, conv_id, mid, text, expect_edited, expect_recalled):
    ad = _FakeDeliveryAdapter(with_recall=(mid is not None))
    asyncio.run(_replace_placeholder(ad, object(), _dt_msg(conv_id, "p2p", channel_type=channel_type), mid, text))
    assert ad.calls["edited"] == expect_edited
    assert ad.calls["recalled"] == expect_recalled
    assert ad.calls["sent"] == [text]


def test_collect_reply_raises_user_facing_stream_error(monkeypatch):
    async def _events():
        yield {"type": "thinking", "delta": "内部思考"}
        yield {"type": "error", "error": "模型暂时不可用"}

    monkeypatch.setattr(subscription, "follow_run", lambda run_id: _events())
    with pytest.raises(ChannelRunError, match="模型暂时不可用"):
        asyncio.run(_collect_reply("run_failed"))


def test_markdown_strip_citation_markers():
    assert strip_citation_markers("A[ref:internet_search-1]B[ref:web_fetch-12]") == "AB"
    assert strip_citation_markers("无标记原样") == "无标记原样"
    assert strip_citation_markers("") == ""

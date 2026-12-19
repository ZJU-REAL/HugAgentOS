from integrations.channels.constants import OBSERVE_FILE_INDEX_MAX, OBSERVE_TEXT_MAX
from integrations.channels.inbound_observation import (
    drain_observed,
    observe_attachment_refs,
    observe_message,
    observe_text,
    render_observed_block,
)
from tests.integrations.channels.bot_support import (
    BadRequestError,
    ChannelConnectionRepository,
    DingTalkAdapter,
    LarkAdapter,
    SendResult,
    _FakeConn,
    _dt_msg,
    _inbound,
    _mk_conn,
    _reg_channel_tool,
    _share_sessions,
    _tool_json,
    asyncio,
    bot_to_dict,
    inbound,
    inbound_sessions,
    json,
    pytest,
)


def _observe_file_session(db, name="Q3财报.xlsx", raw=None):
    conn = _mk_conn(db)
    observe_message(
        db, conn,
        _inbound("oc_g1", "group", text="", mid="om_f", sender_name="张三",
                 attachments=[{"kind": "file", "key": "fk_1", "name": name}], raw=raw),
    )
    return conn, inbound_sessions.find_or_create_session(db, conn, _inbound("oc_g1", "group"))


def test_observe_text_truncates_and_keeps_attachment_keys(db_session):
    assert observe_text(_inbound("oc_g1", "group", text="x" * (OBSERVE_TEXT_MAX + 50))) == "x" * OBSERVE_TEXT_MAX + "…"
    assert observe_text(_inbound("oc_g1", "group", text="   ")) == ""
    withfile = _inbound("oc_g1", "group", text="看下这个", attachments=[
        {"kind": "file", "key": "fk", "name": "报表.xlsx"},
        {"kind": "image", "key": "ik", "name": "p.png"},
        {"kind": "file", "name": "无 key 的不要"},
    ])
    assert observe_attachment_refs(withfile) == [
        {"kind": "file", "key": "fk", "name": "报表.xlsx"},
        {"kind": "image", "key": "ik", "name": "p.png"},
    ]


def test_observe_records_file_index_for_lazy_fetch(db_session):
    conn, session = _observe_file_session(db_session, raw={"lark_message_id": "om_f"})
    idx = (session.extra_data or {})["observed_files"]
    assert idx["fk_1"]["name"] == "Q3财报.xlsx" and idx["fk_1"]["message_id"] == "om_f"
    assert idx["fk_1"]["raw"] == {"lark_message_id": "om_f"}

    drain_observed(db_session, session)
    db_session.refresh(session)
    assert "fk_1" in (session.extra_data or {})["observed_files"]

    for i in range(OBSERVE_FILE_INDEX_MAX + 3):
        observe_message(db_session, conn, _inbound("oc_g1", "group", text="", mid=f"om_{i}",
                                                   attachments=[{"kind": "file", "key": f"k{i}", "name": f"f{i}.txt"}]))
    db_session.refresh(session)
    idx = (session.extra_data or {})["observed_files"]
    assert len(idx) == OBSERVE_FILE_INDEX_MAX and "fk_1" not in idx and f"k{OBSERVE_FILE_INDEX_MAX + 2}" in idx


def test_render_observed_block_exposes_attachment_keys():
    block = render_observed_block([
        {"n": "张三", "t": "看下这个", "a": [{"kind": "file", "key": "fk_1", "name": "Q3财报.xlsx"}]},
        {"n": "李四", "t": "收到"},
    ])
    assert "[文件：Q3财报.xlsx｜key=fk_1]" in block and "channel_read_attachment" in block and "李四：收到" in block
    assert "channel_read_attachment" not in render_observed_block([{"n": "李四", "t": "收到"}])


def test_render_observed_block_marks_as_do_not_reply():
    block = render_observed_block([{"n": "张三", "t": "明天几点"}, {"n": "李四", "t": "十点"}])
    assert "张三：明天几点" in block and "李四：十点" in block and "不要逐条回复" in block and block.endswith("\n")


def test_group_listen_mode_validation():
    from integrations.channels.service import _validate_group_listen

    assert _validate_group_listen("lark", "observe_all") == "observe_all"
    assert _validate_group_listen("dingtalk", "observe_all") == "observe_all"
    assert _validate_group_listen("lark", None) == "mention_only"
    for ch, mode in (("lark", "listen_everything"), ("weixin", "observe_all")):
        with pytest.raises(BadRequestError):
            _validate_group_listen(ch, mode)


def test_default_group_listen_mode_is_mention_only(db_session):
    conn = _mk_conn(db_session)
    assert conn.group_listen_mode == "mention_only" and bot_to_dict(conn)["group_listen_mode"] == "mention_only"


def test_inbound_gate_routes_bystander_messages(db_session, monkeypatch):
    chan_id = _mk_conn(db_session).channel_id
    repo = ChannelConnectionRepository(db_session)
    _share_sessions(monkeypatch, db_session)
    started = []

    class _FakeAdapter:
        caps = None
        async def resolve_addressed(self, conn, inbound): return False
        async def send_text(self, *a, **k):
            started.append("sent"); return SendResult.ok("x")

    def _boom(*a, **k):
        started.append("run")
        raise AssertionError("旁听消息不得触发 agent run")

    monkeypatch.setattr(inbound, "get_adapter", lambda ct: _FakeAdapter())
    monkeypatch.setattr("core.chat.runtime.admission.start_run", _boom, raising=False)

    msg = _inbound("oc_g1", "group", text="今天几点开会", mid="mo1", sender_name="张三")
    repo.update(chan_id, {"group_listen_mode": "observe_all"})
    asyncio.run(inbound.process_inbound(msg))
    assert started == []
    session = inbound_sessions.find_or_create_session(db_session, repo.get_by_id(chan_id), msg)
    assert [it["t"] for it in (session.extra_data or {}).get("observed", [])] == ["今天几点开会"]
    assert (session.extra_data or {})["observed"][0]["n"] == "张三"

    repo.update(chan_id, {"group_listen_mode": "mention_only"})
    asyncio.run(inbound.process_inbound(_inbound("oc_g1", "group", text="不该被记下", mid="mo2")))
    fresh = inbound_sessions.find_or_create_session(db_session, repo.get_by_id(chan_id), msg)
    assert [it["t"] for it in (fresh.extra_data or {}).get("observed", [])] == ["今天几点开会"] and started == []


def test_lark_resolve_addressed_matches_bot_open_id(monkeypatch):
    adapter = LarkAdapter()

    def _msg(ids):
        m = _inbound("oc_g1", "group")
        m.mentioned_ids = ids
        return m

    async def _fake_id(conn): return "ou_me"
    monkeypatch.setattr(LarkAdapter, "_bot_open_id", staticmethod(_fake_id))
    assert asyncio.run(adapter.resolve_addressed(_FakeConn(), _msg(["ou_me"]))) is True
    assert asyncio.run(adapter.resolve_addressed(_FakeConn(), _msg(["ou_other_bot"]))) is False
    assert asyncio.run(adapter.resolve_addressed(_FakeConn(), _msg([]))) is False

    async def _boom(conn): raise RuntimeError("bot/v3/info 502")
    monkeypatch.setattr(LarkAdapter, "_bot_open_id", staticmethod(_boom))
    assert asyncio.run(adapter.resolve_addressed(_FakeConn(), _msg(["ou_other"]))) is True

    async def _empty(conn): return ""
    monkeypatch.setattr(LarkAdapter, "_bot_open_id", staticmethod(_empty))
    assert asyncio.run(adapter.resolve_addressed(_FakeConn(), _msg(["ou_other"]))) is True


def test_dingtalk_extracts_attachments_by_msgtype():
    a = DingTalkAdapter()
    base = {"conversationType": "1", "conversationId": "cid", "msgId": "m1", "robotCode": "ding_robot_1"}

    f = a.parse_inbound(_FakeConn(), {**base, "msgtype": "file", "content": {"downloadCode": "dc_1", "fileName": "合同.pdf", "spaceId": "s", "fileId": "fi"}})
    assert f.attachments == [{"kind": "file", "key": "dc_1", "name": "合同.pdf"}] and f.text == "" and f.raw["dingtalk_robot_code"] == "ding_robot_1"

    p = a.parse_inbound(_FakeConn(), {**base, "msgtype": "picture", "content": {"downloadCode": "dc_2", "pictureDownloadCode": "pdc"}})
    assert p.attachments[0]["kind"] == "image" and p.attachments[0]["key"] == "dc_2"
    assert a.parse_inbound(_FakeConn(), {**base, "msgtype": "picture", "content": {"pictureDownloadCode": "pdc"}}).attachments[0]["key"] == "pdc"

    r = a.parse_inbound(_FakeConn(), {**base, "msgtype": "richText", "content": {"richText": [{"text": "看图"}, {"downloadCode": "dc_3"}]}})
    assert r.text == "看图" and r.attachments[0]["key"] == "dc_3"
    assert a.parse_inbound(_FakeConn(), {**base, "msgtype": "file", "content": {}}) is None
    assert a.parse_inbound(_FakeConn(), {**base, "msgtype": "file"}) is None


def test_dingtalk_download_resource_two_hop(monkeypatch):
    import httpx as _httpx

    a, calls = DingTalkAdapter(), []

    class _Resp:
        def __init__(self, code=200, payload=None, content=b""):
            self.status_code, self._p, self.content = code, payload or {}, content
            self.text = json.dumps(self._p)
        def json(self): return self._p

    class _Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, headers=None, json=None):
            calls.append(("post", url, json)); return _Resp(200, {"downloadUrl": "https://dl.example/x.file"})
        async def get(self, url):
            calls.append(("get", url, None)); return _Resp(200, content=b"PDFBYTES")

    async def _tok(app_id, secret): return "tk"
    monkeypatch.setattr(_httpx, "AsyncClient", lambda **kw: _Client())
    monkeypatch.setattr(DingTalkAdapter, "_access_token", staticmethod(_tok))

    msg = _dt_msg("cid", "group", message_id="m1", raw={"dingtalk_robot_code": "rc_1"})
    assert asyncio.run(a.download_resource(_FakeConn(), msg, {"kind": "file", "key": "dc_1"})) == b"PDFBYTES"
    assert calls[0][1].endswith("/v1.0/robot/messageFiles/download")
    assert calls[0][2] == {"downloadCode": "dc_1", "robotCode": "rc_1"}
    assert asyncio.run(a.download_resource(_FakeConn(), _dt_msg("cid", "group"), {"key": "dc_1"})) is None
    assert asyncio.run(a.download_resource(_FakeConn(), msg, {"key": ""})) is None


def test_channel_read_attachment_fetches_and_stores(db_session, monkeypatch):
    _, session = _observe_file_session(db_session, raw={"lark_message_id": "om_f"})
    monkeypatch.setattr("core.db.engine.SessionLocal", lambda: db_session)
    seen = {}

    class _Ad:
        async def download_resource(self, conn, inbound, att):
            seen.update(message_id=inbound.message_id, raw=dict(inbound.raw or {}), key=att.get("key"))
            return b"XLSXBYTES"

    monkeypatch.setattr("integrations.channels.registry.get_adapter", lambda ct: _Ad())
    out = _tool_json(asyncio.run(_reg_channel_tool(str(session.user_id), session.chat_id)("fk_1")))
    assert "error" not in out and out["filename"] == "Q3财报.xlsx" and out["size"] == len(b"XLSXBYTES")
    assert out["file_id"] and "read_artifact" in out["next"]
    assert seen == {"key": "fk_1", "message_id": "om_f", "raw": {"lark_message_id": "om_f"}}


def test_channel_read_attachment_rejects_unknown_and_foreign(db_session, monkeypatch):
    _, session = _observe_file_session(db_session, name="a.xlsx")
    monkeypatch.setattr("core.db.engine.SessionLocal", lambda: db_session)

    tool = _reg_channel_tool(str(session.user_id), session.chat_id)
    assert "不能为空" in _tool_json(asyncio.run(tool("  ")))["error"]
    assert "未找到" in _tool_json(asyncio.run(tool("no_such_key")))["error"]
    assert "无权" in _tool_json(asyncio.run(_reg_channel_tool("someone_else", session.chat_id)("fk_1")))["error"]
    assert "渠道会话" in _tool_json(asyncio.run(_reg_channel_tool("u_o", None)("fk_1")))["error"]


def test_inbound_channel_origin_carries_channel_type(db_session, monkeypatch):
    chan_id = _mk_conn(db_session).channel_id
    _share_sessions(monkeypatch, db_session)
    captured = {}

    class _Ad:
        caps = None
        async def resolve_addressed(self, conn, inbound): return True
        async def send_text(self, *a, **k): return SendResult.ok("x")
        async def send_placeholder(self, *a, **k): return SendResult.ok("ph")

    async def _fake_start_run(**kwargs):
        captured.update(kwargs.get("context") or {})
        raise RuntimeError("stop here — 只验证 context 组装")

    monkeypatch.setattr(inbound, "get_adapter", lambda ct: _Ad())
    monkeypatch.setattr("core.chat.context.collect_historical_attachments", lambda *a, **k: [])
    monkeypatch.setattr("core.chat.runtime.admission.start_run", _fake_start_run)

    asyncio.run(inbound.process_inbound(_inbound("oc_g1", "group", text="帮我看看群里发的文件", mid="mco1")))
    origin = captured.get("channel_origin") or {}
    assert origin["channel_type"] == "lark" and origin["chat_type"] == "group"
    assert origin["conversation_id"] == "oc_g1" and origin["channel_id"] == chan_id

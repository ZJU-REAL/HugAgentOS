import glob
import time

from integrations.channels.constants import (
    HISTORY_COLDSTART_WINDOW_H,
    HISTORY_MAX_FAILURES,
    HISTORY_MAX_TOTAL_CHARS,
    OBSERVE_TEXT_MAX,
)
from integrations.channels.inbound_history import pull_history as _pull_history
from tests.integrations.channels.bot_support import (
    DingTalkAdapter,
    LarkAdapter,
    _HistAdapter,
    _dt_msg,
    _dws_conn,
    _hist,
    _mk_group_session,
    asyncio,
    json,
    re,
)


def test_history_pull_is_incremental_and_dedupes(db_session, monkeypatch):
    conn, msg, session = _mk_group_session(db_session, monkeypatch, "oc_g1", "m_at1")
    t0 = int(time.time() * 1000) - 3_600_000
    ad = _HistAdapter([
        [_hist("h1", "周三评审会", t0), _hist("h2", "地点 302", t0 + 1_000)],
        [_hist("h2", "地点 302", t0 + 1_000), _hist("h3", "带上季度数据", t0 + 2_000)],
    ])
    assert asyncio.run(_pull_history(ad, conn, msg, session.chat_id)) == 2
    assert ad.calls[0]["since_ms"] > 0 and ad.calls[0]["limit"] == 80
    assert asyncio.run(_pull_history(ad, conn, msg, session.chat_id)) == 1
    assert ad.calls[1]["since_ms"] == t0 + 1_000
    db_session.refresh(session)
    assert [it["t"] for it in (session.extra_data or {})["observed"]] == ["周三评审会", "地点 302", "带上季度数据"]


def test_history_pull_respects_budget_and_truncation(db_session, monkeypatch):
    conn, msg, session = _mk_group_session(db_session, monkeypatch, "oc_g2", "m_at2")
    now = int(time.time() * 1000)
    ad = _HistAdapter([[_hist(f"b{i}", "x" * 5000, now - 60_000 + i) for i in range(10)]])
    n = asyncio.run(_pull_history(ad, conn, msg, session.chat_id))
    db_session.refresh(session)
    entries = (session.extra_data or {})["observed"]
    assert n == len(entries)
    assert all(len(e["t"]) <= OBSERVE_TEXT_MAX + 1 for e in entries)
    assert sum(len(e["t"]) for e in entries) <= HISTORY_MAX_TOTAL_CHARS


def test_history_pull_records_attachment_handles(db_session, monkeypatch):
    conn, msg, session = _mk_group_session(db_session, monkeypatch, "oc_g3", "m_at3")
    ad = _HistAdapter([[
        _hist("hf1", "看下这个", int(time.time() * 1000) - 60_000,
              attachments=[{"kind": "file", "key": "fk_h", "name": "周报.docx"}]),
    ]])
    asyncio.run(_pull_history(ad, conn, msg, session.chat_id))
    db_session.refresh(session)
    idx = (session.extra_data or {})["observed_files"]
    assert idx["fk_h"]["name"] == "周报.docx" and idx["fk_h"]["message_id"] == "hf1"
    assert idx["fk_h"]["raw"] == {"lark_message_id": "hf1"}


def test_history_pull_degrades_and_stops_retrying(db_session, monkeypatch):
    conn, msg, session = _mk_group_session(db_session, monkeypatch, "oc_g4", "m_at4")

    class _Broken:
        calls = 0
        async def fetch_history(self, conn, conversation_id, *, since_ms, limit, newest_first=False):
            type(self).calls += 1
            raise RuntimeError("接口 500")

    bad = _Broken()
    for _ in range(HISTORY_MAX_FAILURES + 3):
        assert asyncio.run(_pull_history(bad, conn, msg, session.chat_id)) == 0
    assert _Broken.calls == HISTORY_MAX_FAILURES
    assert asyncio.run(_pull_history(object(), conn, msg, session.chat_id)) == 0


def test_lark_history_item_parsing():
    item = LarkAdapter._history_item({
        "message_id": "om_1", "msg_type": "text", "create_time": "1700000000000",
        "sender": {"id": "ou_abcdef123"}, "body": {"content": json.dumps({"text": "@_user_1 周三评审"})},
    })
    assert item.message_id == "om_1" and item.ts_ms == 1700000000000 and item.text == "周三评审"
    assert item.raw == {"lark_message_id": "om_1"}

    f = LarkAdapter._history_item({
        "message_id": "om_2", "msg_type": "file", "create_time": "1",
        "sender": {"id": "ou_x"}, "body": {"content": json.dumps({"file_key": "fk", "file_name": "a.pdf"})},
    })
    assert f.attachments == [{"kind": "file", "key": "fk", "name": "a.pdf"}]
    assert LarkAdapter._history_item({"message_id": "om_3", "deleted": True}) is None
    assert LarkAdapter._history_item({"message_id": "om_4", "msg_type": "sticker", "body": {"content": "{}"}}) is None


def test_dingtalk_fetch_history_requires_owner():
    assert asyncio.run(DingTalkAdapter().fetch_history(_dws_conn(""), "cid", since_ms=0, limit=5)) == []


def test_dingtalk_fetch_history_dws_call_shape(monkeypatch):
    seen = {}

    async def _fake_run(user_id, args, timeout=40):
        seen.update(user_id=user_id, args=args, timeout=timeout)
        return (json.dumps({"success": True, "result": {"messages": [
            {"msgId": "m1", "senderNick": "张三", "content": "本周进展", "createTime": 1700000000000},
            {"msgId": "m2", "senderNick": "李四", "content": "   "},
        ]}}), "", 0)

    monkeypatch.setattr("integrations.dingtalk.service._run_dws", _fake_run)
    items = asyncio.run(DingTalkAdapter().fetch_history(_dws_conn("u_owner"), "cid_x", since_ms=1_700_000_000_000, limit=9))
    args = seen["args"]
    assert seen["user_id"] == "u_owner" and seen["timeout"] <= 10 and args[:3] == ["chat", "message", "list"]
    assert args[args.index("--group") + 1] == "cid_x" and args[args.index("--limit") + 1] == "9"
    assert args[args.index("--format") + 1] == "json"
    assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", args[args.index("--time") + 1])
    assert [(i.message_id, i.sender_name, i.text) for i in items] == [("m1", "张三", "本周进展")]


def test_dingtalk_fetch_history_degrades(monkeypatch):
    a = DingTalkAdapter()

    async def _not_logged_in(u, args, timeout=40): return ("", "未登录，请先执行 dws auth login", 2)
    async def _garbage(u, args, timeout=40): return ("not json at all", "", 0)
    async def _boom(u, args, timeout=40): raise RuntimeError("子进程炸了")

    for fn in (_not_logged_in, _garbage, _boom):
        monkeypatch.setattr("integrations.dingtalk.service._run_dws", fn)
        assert asyncio.run(a.fetch_history(_dws_conn(), "cid", since_ms=0, limit=5)) == []


def test_dingtalk_parse_dws_history_real_shape():
    p = DingTalkAdapter._parse_dws_history
    items = p({"errorCode": None, "result": {"hasMore": True, "messages": [{
        "content": "@HugAgentOS 你再看看 现在可以查到了吗", "createTime": "2026-08-08 21:57:33",
        "openConversationId": "cidaKkLSKoy6sVI9cklpK2LWw==", "openMessageId": "msgpUQWt9mBVdjLj788Z/nnww==",
        "sender": "朱路浩",
    }]}})
    assert len(items) == 1
    it = items[0]
    assert it.message_id == "msgpUQWt9mBVdjLj788Z/nnww==" and it.sender_name == "朱路浩" and it.ts_ms > 1_700_000_000_000

    ts = DingTalkAdapter._dws_ts_ms
    assert ts("2026-08-08 21:57:33") > 0 and ts(1786197795294) == 1786197795294 and ts("1786197795294") == 1786197795294
    assert ts("") == 0 and ts(None) == 0 and ts("不是时间") == 0
    assert [i.text for i in p({"messages": [{"openMessageId": "2", "content": "b"}]})] == ["b"]
    assert p({"success": False}) == [] and p({"errorCode": "40001"}) == [] and p({}) == [] and p(None) == []


def test_history_coldstart_takes_newest_end(db_session, monkeypatch):
    conn, msg, session = _mk_group_session(db_session, monkeypatch, "oc_cold", "m_cold")
    now = int(time.time() * 1000)
    ad = _HistAdapter([[_hist(f"c{i}", "x" * 4000, now - i * 60_000, name=f"甲{i:02d}") for i in range(30)]])
    n = asyncio.run(_pull_history(ad, conn, msg, session.chat_id))

    assert ad.calls[0]["newest_first"] is True and HISTORY_COLDSTART_WINDOW_H == 168
    assert now - ad.calls[0]["since_ms"] <= 168 * 3600 * 1000 + 60_000
    db_session.refresh(session)
    entries = (session.extra_data or {})["observed"]
    names = [e["n"] for e in entries]
    assert len(entries) == n and 0 < len(entries) < 30 and "甲00" in names and "甲29" not in names
    assert names == sorted(names, key=lambda x: -int(x[1:]))


def test_history_incremental_is_not_newest_first(db_session, monkeypatch):
    conn, msg, session = _mk_group_session(db_session, monkeypatch, "oc_inc", "m_inc")
    t0 = int(time.time() * 1000) - 3_600_000
    ad = _HistAdapter([[_hist("i1", "第一条", t0)], [_hist("i2", "第二条", t0 + 1000)]])
    asyncio.run(_pull_history(ad, conn, msg, session.chat_id))
    asyncio.run(_pull_history(ad, conn, msg, session.chat_id))
    assert ad.calls[0]["newest_first"] is True and ad.calls[1]["newest_first"] is False and ad.calls[1]["since_ms"] == t0


def test_dingtalk_history_extracts_file_handles():
    raw = "[文件] 项目周报.docx fileId: X6GRezwJl2LLnwYYTgZMNMzbWdqbropQ 注意：如需下载使用dws drive download命令下载"
    text, refs = DingTalkAdapter._extract_dws_files(raw)
    assert refs == [{"kind": "file", "key": "X6GRezwJl2LLnwYYTgZMNMzbWdqbropQ", "name": "项目周报.docx"}] and text == ""
    assert DingTalkAdapter._extract_dws_files("[图片] shot.png fileId: ABC123")[1][0]["kind"] == "image"
    assert DingTalkAdapter._extract_dws_files("就是一句普通的话") == ("就是一句普通的话", [])
    items = DingTalkAdapter._parse_dws_history({"result": {"messages": [
        {"openMessageId": "m1", "sender": "朱路浩", "createTime": "2026-08-08 22:03:21", "content": raw},
    ]}})
    assert items[0].attachments[0]["key"] == "X6GRezwJl2LLnwYYTgZMNMzbWdqbropQ" and items[0].raw == {"dws_drive": True}


def test_dingtalk_download_routes_history_files_to_drive(monkeypatch, tmp_path):
    calls = []

    async def _fake_run(user_id, args, timeout=40):
        calls.append(args)
        with open(args[args.index("--output") + 1], "wb") as fh:
            fh.write(b"DOCXBYTES")
        return ('{"success": true}', "", 0)

    monkeypatch.setattr("integrations.dingtalk.service._run_dws", _fake_run)
    a, conn = DingTalkAdapter(), _dws_conn("u_owner")
    got = asyncio.run(a.download_resource(conn, _dt_msg("cid", "group", raw={"dws_drive": True}), {"kind": "file", "key": "FID1"}))
    assert got == b"DOCXBYTES" and calls[0][:2] == ["drive", "download"] and calls[0][calls[0].index("--node") + 1] == "FID1"
    assert not glob.glob("/tmp/dws_dl_*")
    assert asyncio.run(a.download_resource(conn, _dt_msg("cid", "group"), {"key": "dc"})) is None and len(calls) == 1

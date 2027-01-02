import glob

from integrations.channels.inbound_observation import record_observed_batch
from integrations.channels.inbound_sessions import find_or_create_session
from integrations.channels.protocol import ChannelResourceError
from tests.integrations.channels.bot_support import (
    DingTalkAdapter,
    _dt_msg,
    _dws_conn,
    _inbound,
    _mk_conn,
    _reg_channel_tool,
    _tool_json,
    asyncio,
    json,
    pytest,
)


def test_dingtalk_dws_download_degrades(monkeypatch):
    async def _fail(user_id, args, timeout=40):
        return ("", "no permission", 1)

    monkeypatch.setattr("integrations.dingtalk.service._run_dws", _fail)
    a = DingTalkAdapter()
    assert asyncio.run(a._download_via_dws(_dws_conn(), "FID")) is None
    assert not glob.glob("/tmp/dws_dl_*")
    assert asyncio.run(a._download_via_dws(_dws_conn(""), "FID")) is None


def test_dingtalk_history_extracts_online_doc_links():
    card = (
        "季度工作台账\n创建者：张三\n![image](https://img.alicdn.com/x.png)\n"
        "[https://alidocs.dingtalk.com/i/nodes/NODEabc123XYZ?corpId=d1]"
        "(https://alidocs.dingtalk.com/i/nodes/NODEabc123XYZ?corpId=d1)"
    )
    text, refs = DingTalkAdapter._extract_dws_files(card)
    assert refs == [{"kind": "doc", "key": "NODEabc123XYZ", "name": "季度工作台账"}]
    assert text == "" and len(refs) == 1


def test_dingtalk_doc_read_surfaces_real_reason(monkeypatch):
    cross_org = json.dumps({"error": {
        "category": "api",
        "message": "出于安全考虑，不支持跨组织访问数据，该数据属于组织 A，而 MCP 工具配置的组织为 B",
        "server_error_code": "forbidden.accessDenied",
    }}, ensure_ascii=False)

    async def _refused(user_id, args, timeout=40):
        return (cross_org, "", 1)

    monkeypatch.setattr("integrations.dingtalk.service._run_dws", _refused)
    a, conn, msg = DingTalkAdapter(), _dws_conn(), _dt_msg("cid", "group")
    with pytest.raises(ChannelResourceError, match="跨组织"):
        asyncio.run(a.download_resource(conn, msg, {"kind": "doc", "key": "NODE1"}))

    async def _ok(user_id, args, timeout=40):
        assert args[:2] == ["doc", "read"] and args[args.index("--content-format") + 1] == "markdown"
        return (json.dumps({"content": "# 台账\n第一行"}, ensure_ascii=False), "", 0)

    monkeypatch.setattr("integrations.dingtalk.service._run_dws", _ok)
    assert asyncio.run(a.download_resource(conn, msg, {"kind": "doc", "key": "NODE1"})).decode("utf-8").startswith("# 台账")
    assert DingTalkAdapter._dws_business_error('{"result":{"a":1}}') is None
    assert DingTalkAdapter._dws_business_error("not json") is None


def test_channel_read_attachment_names_docs_with_md_extension(db_session, monkeypatch):
    from core.workspace.files.content.parsers.file_parser import parse_file

    conn = _mk_conn(db_session)
    session = find_or_create_session(db_session, conn, _inbound("oc_doc", "group", mid="m_doc"))
    record_observed_batch(db_session, session, [], {
        "NODE1": {"name": "季度工作台账", "kind": "doc", "message_id": "m1", "raw": {}},
        "FID2": {"name": "报表.xlsx", "kind": "file", "message_id": "m2", "raw": {}},
    })
    monkeypatch.setattr("core.foundation.db.engine.SessionLocal", lambda: db_session)

    class _Ad:
        async def download_resource(self, conn, inbound, att):
            return b"# tai zhang"

    monkeypatch.setattr("integrations.channels.registry.get_adapter", lambda ct: _Ad())
    tool = _reg_channel_tool(str(session.user_id), session.chat_id)
    doc = _tool_json(asyncio.run(tool("NODE1")))
    assert doc["filename"].endswith(".md") and doc["mime_type"].startswith("text/")
    assert parse_file(b"# tai zhang", doc["filename"]) == "# tai zhang"
    assert parse_file(b"# tai zhang", "季度工作台账") is None
    assert _tool_json(asyncio.run(tool("FID2")))["filename"] == "报表.xlsx"

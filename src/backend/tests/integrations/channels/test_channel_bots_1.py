from tests.integrations.channels.bot_support import (
    AccessDeniedError,
    BadRequestError,
    ChannelConnectionRepository,
    InboundMsg,
    LarkAdapter,
    _FakeConn,
    _inbound,
    _lark_event,
    _mk_conn,
    _mk_user,
    _share_sessions,
    asyncio,
    base64,
    channel_service,
    hashlib,
    inbound_attachments,
    inbound_sessions,
    inbound_state,
    json,
    pytest,
)


@pytest.mark.parametrize(
    "uid,meta,preoccupy,kwargs,exc",
    [
        ("u_deny", {}, False, {"channel_type": "lark", "app_id": "cli_a", "app_secret": "s"}, AccessDeniedError),
        ("u_ok", {"can_create_channel_bot": True}, True, {"channel_type": "lark", "app_id": "cli_dup", "app_secret": "s"}, BadRequestError),
        ("u_ch", {"can_create_channel_bot": True}, False, {"channel_type": "telegram", "app_id": "a", "app_secret": "s"}, BadRequestError),
        ("u_ag", {"can_create_channel_bot": True}, False, {"channel_type": "lark", "app_id": "cli_ag2", "app_secret": "s", "agent_id": "nope_agent"}, BadRequestError),
    ],
    ids=["denied_without_capability", "token_lock", "unknown_channel", "unknown_agent"],
)
def test_create_bot_pre_network_rejections(db_session, monkeypatch, uid, meta, preoccupy, kwargs, exc):
    _mk_user(db_session, uid, meta=meta)
    if preoccupy:
        ChannelConnectionRepository(db_session).create({
            "channel_id": "chan_pre", "owner_user_id": uid, "channel_type": "lark",
            "app_id": "cli_dup", "config": {}, "status": "connected",
        })
    _share_sessions(monkeypatch, db_session)
    with pytest.raises(exc):
        asyncio.run(channel_service.create_bot(uid, **kwargs))


def test_lark_parse_inbound_group():
    payload = _lark_event(
        {
            "chat_id": "oc_group1", "chat_type": "group", "message_id": "om_1",
            "message_type": "text", "content": json.dumps({"text": "@_user_1 汇报一下"}),
        },
        sender_open_id="ou_alice",
    )
    msg = LarkAdapter().parse_inbound(_FakeConn(), payload)
    assert isinstance(msg, InboundMsg)
    assert msg.text == "汇报一下" and msg.chat_type == "group"
    assert msg.external_conversation_id == "oc_group1" and msg.sender_id == "ou_alice"
    assert msg.raw["lark_chat_id"] == "oc_group1"


def test_lark_parse_inbound_skips_non_message():
    adapter = LarkAdapter()
    assert adapter.parse_inbound(_FakeConn(), {"type": "url_verification"}) is None
    assert adapter.parse_inbound(_FakeConn(), _lark_event({"message_type": "image", "chat_id": "x"}, sender_open_id=None)) is None


def test_lark_aes_decrypt_roundtrip():
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    encrypt_key = "my-encrypt-key"
    plain = json.dumps({"type": "url_verification", "challenge": "abc"}).encode("utf-8")
    key = hashlib.sha256(encrypt_key.encode()).digest()
    iv = b"\x00" * 16
    pad = 16 - (len(plain) % 16)
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    token = base64.b64encode(iv + enc.update(plain + bytes([pad]) * pad) + enc.finalize()).decode()
    assert LarkAdapter._aes_decrypt(token, encrypt_key)["challenge"] == "abc"


def test_conv_lock_serializes_same_conversation():
    order = []

    async def _fake(msg, tag, delay):
        async with inbound_state.conv_locks[inbound_sessions.conv_key(msg)]:
            order.append(f"{tag}-start")
            await asyncio.sleep(delay)
            order.append(f"{tag}-end")

    async def _run():
        await asyncio.gather(_fake(_inbound("A", "group", text="x"), "a1", 0.05), _fake(_inbound("A", "group", text="x"), "a2", 0.01))

    asyncio.run(_run())
    assert order == ["a1-start", "a1-end", "a2-start", "a2-end"]


def test_outbound_synthetic_msg_targets_conversation():
    from integrations.channels.outbound import _synthetic_msg

    m = _synthetic_msg("chan_x", "lark", "oc_group9")
    assert m.external_conversation_id == "oc_group9"
    assert LarkAdapter()._chat_id(m) == "oc_group9"


def test_inbound_session_keying(db_session):
    conn = _mk_conn(db_session)
    s1 = inbound_sessions.find_or_create_session(db_session, conn, _inbound("oc_g1", "group"))
    s2 = inbound_sessions.find_or_create_session(db_session, conn, _inbound("oc_g1", "group", mid="m2"))
    assert s1.chat_id == s2.chat_id and s1.user_id == "u_o"
    assert s1.channel_id == "chan_in" and s1.external_conversation_id == "oc_g1"
    assert inbound_sessions.find_or_create_session(db_session, conn, _inbound("oc_p2", "p2p")).chat_id != s1.chat_id


def test_lark_parse_file_and_image_messages():
    adapter = LarkAdapter()
    base = {"chat_id": "oc_1", "chat_type": "p2p", "message_id": "om_9"}
    m = adapter.parse_inbound(_FakeConn(), _lark_event({**base, "message_type": "file", "content": json.dumps({"file_key": "fk_1", "file_name": "数据.xlsx"})}))
    assert m.text == "" and m.attachments == [{"kind": "file", "key": "fk_1", "name": "数据.xlsx"}]
    assert m.raw["lark_message_id"] == "om_9"
    m2 = adapter.parse_inbound(_FakeConn(), _lark_event({**base, "message_type": "image", "content": json.dumps({"image_key": "ik_2"})}))
    assert m2.attachments[0]["kind"] == "image" and m2.attachments[0]["key"] == "ik_2"


def test_lark_parse_post_extracts_text_and_images():
    post = _lark_event({
        "chat_id": "oc_1", "chat_type": "group", "message_id": "om_p", "message_type": "post",
        "content": json.dumps({"title": "周报", "content": [[{"tag": "text", "text": "完成了"}, {"tag": "img", "image_key": "ik_x"}]]}),
    })
    m = LarkAdapter().parse_inbound(_FakeConn(), post)
    assert "周报" in m.text and "完成了" in m.text
    assert any(a["key"] == "ik_x" for a in m.attachments)


def test_inbound_ingest_attachments_stores_artifact(db_session, monkeypatch):
    import core.workspace.files.storage as cs
    from core.foundation.db.models import Artifact

    conn = _mk_conn(db_session)
    _share_sessions(monkeypatch, db_session)

    class _Adapter:
        async def download_resource(self, conn, msg, att):
            return b"hello world bytes"

    class _Storage:
        def upload_bytes(self, content, key):
            return f"/local/{key}"

    monkeypatch.setattr(cs, "get_storage", lambda: _Storage())
    msg = _inbound("oc_1", "p2p", text="", mid="mf1", attachments=[{"kind": "file", "key": "fk_1", "name": "note.txt"}])
    files = asyncio.run(inbound_attachments.ingest_attachments(_Adapter(), conn, "u_o", "chat_x", msg))

    assert len(files) == 1
    f = files[0]
    assert f["name"] == "note.txt" and f["file_id"].startswith("ua_") and f["download_url"] == f"/files/{f['file_id']}"
    row = db_session.query(Artifact).filter(Artifact.artifact_id == f["file_id"]).first()
    assert row is not None and row.user_id == "u_o" and row.chat_id == "chat_x"
    assert row.extra_data["source"] == "channel_upload" and row.size_bytes == len(b"hello world bytes")


def test_inbound_resource_scope_narrows(db_session):
    conn = _mk_conn(db_session)
    assert inbound_sessions.resolve_enabled(db_session, conn, "u_o")["enabled_kbs"] is None
    conn.resource_scope = {"kb_ids": ["k1", "k2"], "skill_ids": ["sk1"]}
    db_session.commit()
    out2 = inbound_sessions.resolve_enabled(db_session, conn, "u_o")
    assert out2["enabled_kbs"] == ["k1", "k2"] and out2["enabled_skills"] == ["sk1"]

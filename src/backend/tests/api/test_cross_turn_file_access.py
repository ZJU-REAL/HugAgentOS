"""Integration-style tests for the cross-turn file access feature.

Exercises the three building blocks that together let the agent read files
from previous turns (both user-uploaded and AI-generated):

- `_collect_historical_attachments` in api/routes/v1/chats/__init__.py: queries the
  Artifact table by chat_id — covers user uploads AND AI-generated files.
- `_build_historical_files_context` in core/llm/runtime/hooks.py: renders the list
  into a prompt block labeled by provenance.
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import core.chat.context as chat_context
from core.llm.runtime.file_context import build_historical_files_context as _build_historical_files_context
from tests.db_support import share_factory


def _make_msg(role, extra_data, created_at=None):
    return SimpleNamespace(role=role, extra_data=extra_data or {}, created_at=created_at or datetime.utcnow())


def _make_art(
    artifact_id,
    user_id="user_1",
    summary="a summary",
    filename="file.txt",
    mime_type="text/plain",
    deleted=False,
    source="user_upload",
    parsed_text=None,
    created_at=None,
    chat_id="chat_x",
    extra_data=None,
):
    return SimpleNamespace(
        artifact_id=artifact_id,
        user_id=user_id,
        chat_id=chat_id,
        filename=filename,
        title=filename,
        mime_type=mime_type,
        summary=summary,
        parsed_text=parsed_text,
        parsed_at=None,
        parse_error=None,
        deleted_at=datetime.utcnow() if deleted else None,
        extra_data={"source": source} if extra_data is None else extra_data,
        created_at=created_at or datetime.utcnow(),
    )


class _MockQuery:
    """Mock SQLAlchemy query: order_by() reverses ascending rows so .limit(N) keeps most recent N."""

    def __init__(self, rows):
        self._rows = rows

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return _MockQuery(list(reversed(self._rows)))

    def limit(self, n):
        return _MockQuery(self._rows[:n])

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None


class _MockSession:
    """Route queries by model: ChatMessage -> messages, Artifact -> artifacts."""

    def __init__(self, artifacts=None, messages=None):
        self._artifacts = artifacts or []
        self._messages = messages or []
        self.committed = False

    def query(self, model, *more):
        try:
            from core.db.models import Artifact as ArtifactModel
        except Exception:
            return _MockQuery(self._artifacts)
        if more:
            # The history scan selects only the file lists of each message.
            return _MockQuery(
                [((m.extra_data or {}).get("attachments"), (m.extra_data or {}).get("artifacts")) for m in self._messages]
            )
        if model is ArtifactModel:
            return _MockQuery(self._artifacts)
        return _MockQuery([])

    def commit(self):
        self.committed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _collect(monkeypatch, *, messages=(), artifacts=(), exclude=None):
    share_factory(monkeypatch, lambda: _MockSession(artifacts=list(artifacts), messages=list(messages)))
    return chat_context.collect_historical_attachments(
        "chat_x", "user_1", set() if exclude is None else exclude
    )


def test_collect_historical_includes_user_uploaded(monkeypatch):
    t0 = datetime.utcnow()
    messages = [
        _make_msg("user", {"attachments": [{"file_id": "ua_1"}]}, t0),
        _make_msg("user", {"attachments": [{"file_id": "ua_2"}]}, t0 + timedelta(seconds=5)),
    ]
    artifacts = [
        _make_art("ua_1", summary="PDF summary A", filename="report.pdf", source="user_upload"),
        _make_art(
            "ua_2",
            summary="XLSX summary B",
            filename="table.xlsx",
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            source="user_upload",
        ),
    ]
    result = _collect(monkeypatch, messages=messages, artifacts=artifacts)
    assert [r["file_id"] for r in result] == ["ua_1", "ua_2"]
    assert (result[0]["summary"], result[0]["source"]) == ("PDF summary A", "user_upload")


def test_collect_historical_includes_ai_generated_from_assistant_messages(monkeypatch):
    """AI-generated artifacts live in assistant messages' extra_data['artifacts']. Must be scanned too."""
    t0 = datetime.utcnow()
    messages = [
        _make_msg("user", {"attachments": [{"file_id": "ua_1"}]}, t0),
        _make_msg(
            "assistant",
            {"artifacts": [{"file_id": "ai_rpt1", "name": "report.docx"}, {"file_id": "ai_chart1", "name": "chart.png"}]},
            t0 + timedelta(seconds=5),
        ),
    ]
    artifacts = [
        _make_art("ua_1", filename="user.pdf", source="user_upload"),
        _make_art(
            "ai_rpt1",
            filename="annual_report.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            summary="Q4 financial review",
            source="ai_generated",
        ),
        _make_art("ai_chart1", filename="sales_chart.png", mime_type="image/png", source="ai_generated"),
    ]
    result = _collect(monkeypatch, messages=messages, artifacts=artifacts)
    ids = [r["file_id"] for r in result]
    assert "ua_1" in ids and "ai_rpt1" in ids and "ai_chart1" in ids
    sources = {r["file_id"]: r["source"] for r in result}
    assert (sources["ua_1"], sources["ai_rpt1"]) == ("user_upload", "ai_generated")


def test_collect_historical_finds_imported_artifact_from_other_chat(monkeypatch):
    """Imported 'My Space' artifact keeps its original chat_id; scanning current chat messages still finds it."""
    messages = [_make_msg("user", {"attachments": [{"file_id": "ai_imported_rpt"}]})]
    artifacts = [
        _make_art(
            "ai_imported_rpt",
            filename="report.docx",
            summary="第四季度销售同比增长 15%",
            source="ai_generated",
            chat_id="some_OTHER_chat_xyz",
        )
    ]
    result = _collect(monkeypatch, messages=messages, artifacts=artifacts)
    assert [r["file_id"] for r in result] == ["ai_imported_rpt"]
    assert result[0]["summary"] == "第四季度销售同比增长 15%"


def test_collect_historical_infers_source_from_id_prefix(monkeypatch):
    t0 = datetime.utcnow()
    messages = [
        _make_msg("user", {"attachments": [{"file_id": "ua_abc"}]}, t0),
        _make_msg("assistant", {"artifacts": [{"file_id": "chart_xyz"}]}, t0 + timedelta(seconds=5)),
    ]
    artifacts = [
        _make_art("ua_abc", filename="x.pdf", extra_data={}),
        _make_art("chart_xyz", filename="c.png", extra_data={}),
    ]
    by_id = {r["file_id"]: r["source"] for r in _collect(monkeypatch, messages=messages, artifacts=artifacts)}
    assert (by_id["ua_abc"], by_id["chart_xyz"]) == ("user_upload", "ai_generated")


@pytest.mark.parametrize(
    ("messages_spec", "exclude", "expected_ids"),
    [
        pytest.param(
            [({"attachments": [{"file_id": "ua_1"}, {"file_id": "ua_2"}]}, 0)],
            {"ua_1"},
            ["ua_2"],
            id="excludes_current_turn_file_ids",
        ),
        pytest.param(
            [
                ({"attachments": [{"file_id": "ua_1"}]}, 0),
                ({"attachments": [{"file_id": "ua_1"}, {"file_id": "ua_2"}]}, 5),
            ],
            set(),
            ["ua_1", "ua_2"],
            id="dedupes_across_messages",
        ),
    ],
)
def test_collect_historical_filtering_and_dedup(monkeypatch, messages_spec, exclude, expected_ids):
    t0 = datetime.utcnow()
    messages = [_make_msg("user", extra, t0 + timedelta(seconds=dt)) for extra, dt in messages_spec]
    result = _collect(monkeypatch, messages=messages, artifacts=[_make_art("ua_1"), _make_art("ua_2")], exclude=exclude)
    assert [r["file_id"] for r in result] == expected_ids


@pytest.mark.parametrize(
    ("file_id", "artifacts", "check_no_summary"),
    [
        pytest.param("ua_missing", [], False, id="missing_artifact"),
        pytest.param("ua_foreign", [_make_art("ua_foreign", user_id="other_user", summary="secret")], True, id="foreign_user_artifact"),
    ],
)
def test_collect_historical_marks_unavailable_as_deleted(monkeypatch, file_id, artifacts, check_no_summary):
    messages = [_make_msg("user", {"attachments": [{"file_id": file_id}]})]
    result = _collect(monkeypatch, messages=messages, artifacts=artifacts)
    assert result[0]["deleted"] is True
    if check_no_summary:
        assert "summary" not in result[0] or not result[0].get("summary")


def test_collect_historical_empty_inputs_returns_empty():
    assert chat_context.collect_historical_attachments(None, "user_1", set()) == []
    assert chat_context.collect_historical_attachments("", "user_1", set()) == []
    assert chat_context.collect_historical_attachments("c", "", set()) == []


def test_collect_historical_no_messages_returns_empty(monkeypatch):
    assert _collect(monkeypatch) == []


def test_collect_historical_honors_soft_cap(monkeypatch):
    t0 = datetime.utcnow()
    messages = [_make_msg("user", {"attachments": [{"file_id": f"ua_{i:02d}"}]}, t0 + timedelta(seconds=i)) for i in range(50)]
    artifacts = [_make_art(f"ua_{i:02d}", summary="x" * 200, filename=f"f{i}.txt") for i in range(50)]
    result = _collect(monkeypatch, messages=messages, artifacts=artifacts)
    assert 0 < len(result) < 50
    assert result[-1]["file_id"] == "ua_49"


def test_referenced_file_ids_reads_both_lists():
    """Unit test for the low-level extractor: user.attachments + assistant.artifacts."""
    from core.chat.context import _referenced_file_ids

    assert _referenced_file_ids([{"file_id": "ua_1"}, {"file_id": "ua_2"}], None) == ["ua_1", "ua_2"]
    assert _referenced_file_ids(None, [{"file_id": "ai_1"}]) == ["ai_1"]
    assert _referenced_file_ids(None, None) == []
    assert _referenced_file_ids([{"file_id": "  "}, "junk", {"name": "x"}], []) == []


def test_history_scan_reads_only_the_file_lists_not_whole_rows(monkeypatch):
    """The per-turn scan must not pull message bodies or model_steps out of the database."""
    from sqlalchemy import event

    from core.db.models import Artifact, ChatMessage, ChatSession, UserFolder, UserShadow
    from tests.db_support import memory_engine, session_factory

    engine = memory_engine(
        tables=[UserShadow.__table__, ChatSession.__table__, ChatMessage.__table__,
                UserFolder.__table__, Artifact.__table__]
    )
    sessions = session_factory(engine)
    with sessions() as db:
        db.add(UserShadow(user_id="user_1", user_center_id="uc_1", username="u"))
        db.add(ChatSession(chat_id="chat_x", user_id="user_1"))
        big = [{"kind": "assistant", "blocks": [{"type": "text", "text": "x" * 1000}]}]
        rows = [
            ("user", {"attachments": [{"file_id": "ua_1"}]}),
            ("assistant", {"artifacts": [{"file_id": "ai_1"}], "segments": [{"type": "text"}]}),
            ("user", {}),
            ("assistant", {"attachments": [{"file_id": "ua_1"}], "artifacts": None}),
        ]
        for seq, (role, extra) in enumerate(rows, start=1):
            db.add(ChatMessage(message_id=f"m{seq}", chat_id="chat_x", chat_seq=seq, role=role,
                               content="body", model_steps=big, extra_data=extra))
        for fid in ("ua_1", "ai_1"):
            db.add(Artifact(artifact_id=fid, user_id="user_1", chat_id="chat_x", type="document",
                            title=fid, filename=f"{fid}.txt", size_bytes=1, mime_type="text/plain",
                            storage_key=f"k/{fid}", summary=f"about {fid}"))
        db.commit()
    statements = []
    event.listen(engine, "before_cursor_execute",
                 lambda conn, cursor, statement, *a: statements.append(statement))

    share_factory(monkeypatch, sessions)
    result = chat_context.collect_historical_attachments("chat_x", "user_1", set())

    assert [r["file_id"] for r in result] == ["ua_1", "ai_1"]
    assert result[1]["summary"] == "about ai_1"
    scan = next(s for s in statements if "chat_messages" in s)
    assert "model_steps" not in scan and "content" not in scan and "thinking" not in scan


@pytest.mark.parametrize(
    ("files", "expected_substrings", "any_of"),
    [
        pytest.param(
            [
                {"file_id": "ua_1", "name": "user.pdf", "source": "user_upload", "summary": "S1"},
                {"file_id": "ai_1", "name": "ai.docx", "source": "ai_generated", "summary": "S2"},
            ],
            ("用户上传", "AI 生成", "user.pdf", "ai.docx"),
            (),
            id="labels_source",
        ),
        pytest.param(
            [{"file_id": "ua_1", "name": "report.pdf", "source": "user_upload", "summary": "annual"}],
            ("read_artifact", "ua_1"),
            (),
            id="includes_read_artifact_hint",
        ),
        pytest.param(
            [{"file_id": "ua_1", "name": "gone.pdf", "deleted": True}],
            (),
            ("已删除", "无法读取"),
            id="marks_deleted",
        ),
    ],
)
def test_build_historical_context_rendering(files, expected_substrings, any_of):
    out = _build_historical_files_context(files)
    for token in expected_substrings:
        assert token in out
    if any_of:
        assert any(token in out for token in any_of)


def test_build_historical_context_empty_list_returns_empty():
    assert _build_historical_files_context([]) == ""

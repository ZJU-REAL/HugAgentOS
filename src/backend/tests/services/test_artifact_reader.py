"""Unit tests for core.files.artifacts.reader.

Covers caching hit/miss, ownership check, parse error path. DB is mocked
via an in-memory SQLite fixture from conftest.db_session pattern.
"""
from datetime import datetime
from types import SimpleNamespace

import pytest

from core.files import storage as storage_mod
from core.files.artifacts import reader as ar
from core.files.constants import SOURCE_AI_GENERATED, SOURCE_USER_UPLOAD
from core.files.content import file_parser
from core.infra.exceptions import StorageError
from tests.db_support import share_factory


def _make_artifact_row(**overrides):
    """Build a SimpleNamespace mimicking the Artifact ORM row."""
    defaults = dict(
        artifact_id="ua_test123",
        user_id="user_1",
        chat_id="chat_1",
        filename="doc.txt",
        mime_type="text/plain",
        storage_key="uploads/user_1/doc.txt",
        parsed_text=None,
        summary=None,
        parsed_at=None,
        parse_error=None,
        deleted_at=None,
        size_bytes=100,
        extra_data={"source": "user_upload"},
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class _FakeQuery:
    def __init__(self, row):
        self._row = row

    def filter(self, *args, **kwargs):
        return self

    def first(self):
        return self._row


class _FakeSession:
    def __init__(self, row):
        self._row = row
        self.committed = False

    def query(self, _model):
        return _FakeQuery(self._row)

    def commit(self):
        self.committed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _bind_row(monkeypatch, row) -> _FakeSession:
    sess = _FakeSession(row)
    share_factory(monkeypatch, lambda: sess)
    return sess


@pytest.mark.parametrize(
    ("row_overrides", "file_id", "user_id", "expected", "check_uncommitted"),
    [
        pytest.param({"parsed_text": "cached content"}, "ua_test123", None, "cached content", True, id="cache_hit"),
        pytest.param({"user_id": "owner_a", "parsed_text": "secret"}, "ua_test123", "attacker_b", "", False, id="permission_denied"),
        pytest.param({"user_id": "owner_a", "parsed_text": "ok content"}, "ua_test123", "owner_a", "ok content", False, id="permission_ok"),
        pytest.param({"parsed_text": "content", "deleted_at": datetime.utcnow()}, "ua_test123", None, "", False, id="deleted_artifact"),
        pytest.param(None, "ua_nonexistent", None, "", False, id="missing_artifact"),
    ],
)
def test_fetch_parsed_text_lookup_cases(monkeypatch, row_overrides, file_id, user_id, expected, check_uncommitted):
    row = None if row_overrides is None else _make_artifact_row(**row_overrides)
    sess = _bind_row(monkeypatch, row)
    kwargs = {} if user_id is None else {"user_id": user_id}
    assert ar.fetch_parsed_text(file_id, **kwargs) == expected
    if check_uncommitted:
        assert not sess.committed  # no DB write on hit


def test_fetch_parsed_text_miss_triggers_parse_and_cache(monkeypatch):
    row = _make_artifact_row(parsed_text=None, filename="a.txt")
    sess = _bind_row(monkeypatch, row)
    monkeypatch.setattr(storage_mod, "get_storage", lambda: SimpleNamespace(download_bytes=lambda key: b"raw bytes"))
    monkeypatch.setattr(file_parser, "parse_file", lambda b, name: "parsed text content")

    assert ar.fetch_parsed_text("ua_test123") == "parsed text content"
    assert row.parsed_text == "parsed text content"
    assert row.summary
    assert row.parsed_at is not None
    assert sess.committed


def test_fetch_parsed_text_parse_error_records(monkeypatch):
    row = _make_artifact_row(parsed_text=None)
    _bind_row(monkeypatch, row)

    def _raise(_key):
        raise StorageError("download", "disk err")

    monkeypatch.setattr(storage_mod, "get_storage", lambda: SimpleNamespace(download_bytes=_raise))
    assert ar.fetch_parsed_text("ua_test123") == ""
    assert row.parse_error is not None
    assert "StorageError" in row.parse_error


def test_fetch_parsed_text_empty_file_id():
    assert ar.fetch_parsed_text("") == ""
    assert ar.fetch_parsed_text(None) == ""  # type: ignore[arg-type]


def test_load_artifact_meta_returns_shape(monkeypatch):
    row = _make_artifact_row(
        filename="data.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        size_bytes=4096,
        summary="Sheet 1: Employees",
        parsed_text="long parsed content",
    )
    _bind_row(monkeypatch, row)

    meta = ar.load_artifact_meta("ua_test123")
    assert meta is not None
    assert meta["file_id"] == "ua_test123"
    assert meta["filename"] == "data.xlsx"
    assert meta["mime_type"].endswith("sheet")
    assert meta["summary"] == "Sheet 1: Employees"
    assert meta["has_parsed_text"] is True
    assert meta["source"] == "user_upload"


@pytest.mark.parametrize(
    ("row_overrides", "kwargs"),
    [
        pytest.param({"user_id": "owner_a"}, {"user_id": "attacker_b"}, id="permission_denied"),
        pytest.param({"deleted_at": datetime.utcnow()}, {}, id="deleted"),
    ],
)
def test_load_artifact_meta_unavailable(monkeypatch, row_overrides, kwargs):
    _bind_row(monkeypatch, _make_artifact_row(**row_overrides))
    assert ar.load_artifact_meta("ua_test123", **kwargs) is None


@pytest.mark.parametrize(
    "pairs",
    [
        pytest.param(
            [
                ({"artifact_id": "ai_x", "extra_data": {"source": "user_upload"}}, SOURCE_USER_UPLOAD),
                ({"artifact_id": "ua_x", "extra_data": {"source": "ai_generated"}}, SOURCE_AI_GENERATED),
            ],
            id="extra_data_wins",
        ),
        pytest.param(
            [
                ({"artifact_id": "ua_abc", "extra_data": {}}, SOURCE_USER_UPLOAD),
                ({"artifact_id": "chart_xyz", "extra_data": {}}, SOURCE_AI_GENERATED),
            ],
            id="falls_back_to_id_prefix",
        ),
    ],
)
def test_infer_source(pairs):
    for overrides, expected in pairs:
        assert ar.infer_source(_make_artifact_row(**overrides)) == expected

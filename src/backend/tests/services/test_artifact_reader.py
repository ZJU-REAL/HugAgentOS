"""Cached artifact text: hit, miss, ownership and parse errors."""
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import undefer

from core.workspace.files import storage as storage_mod
from core.workspace.files.artifacts import reader as ar
from core.workspace.files.constants import SOURCE_AI_GENERATED, SOURCE_USER_UPLOAD
from core.workspace.files.content.parsers import file_parser
from core.foundation.infra.exceptions import StorageError
from core.foundation.db.models import Artifact
from core.foundation.infra.time import utc_now


def _make_artifact_row(**overrides):
    defaults = dict(
        artifact_id="ua_test123",
        user_id="user_1",
        type="document",
        title="doc.txt",
        filename="doc.txt",
        mime_type="text/plain",
        storage_key="uploads/user_1/doc.txt",
        storage_url="",
        size_bytes=100,
        extra_data={"source": "user_upload"},
    )
    defaults.update(overrides)
    return Artifact(**defaults)


@pytest.fixture()
def bind_row(memory_sessions):
    """Store the row in a real database; returns a reader of its current state."""
    def bind(row):
        with memory_sessions() as db:
            if row is not None:
                db.add(row)
                db.commit()

        def current(artifact_id="ua_test123"):
            with memory_sessions() as db:
                return db.get(Artifact, artifact_id, options=[undefer(Artifact.parsed_text)])

        return current

    return bind


@pytest.mark.parametrize(
    ("row_overrides", "file_id", "user_id", "expected", "check_uncommitted"),
    [
        pytest.param({"parsed_text": "cached content"}, "ua_test123", None, "cached content", True, id="cache_hit"),
        pytest.param({"user_id": "owner_a", "parsed_text": "secret"}, "ua_test123", "attacker_b", "", False, id="permission_denied"),
        pytest.param({"user_id": "owner_a", "parsed_text": "ok content"}, "ua_test123", "owner_a", "ok content", False, id="permission_ok"),
        pytest.param({"parsed_text": "content", "deleted_at": utc_now()}, "ua_test123", None, "", False, id="deleted_artifact"),
        pytest.param(None, "ua_nonexistent", None, "", False, id="missing_artifact"),
    ],
)
def test_fetch_parsed_text_lookup_cases(bind_row, row_overrides, file_id, user_id, expected, check_uncommitted):
    row = None if row_overrides is None else _make_artifact_row(**row_overrides)
    current = bind_row(row)
    written = current() and current().updated_at
    kwargs = {} if user_id is None else {"user_id": user_id}
    assert ar.fetch_parsed_text(file_id, **kwargs) == expected
    if check_uncommitted:
        assert current().updated_at == written  # no DB write on hit


def test_fetch_parsed_text_miss_triggers_parse_and_cache(monkeypatch, bind_row):
    current = bind_row(_make_artifact_row(parsed_text=None, filename="a.txt"))
    monkeypatch.setattr(storage_mod, "get_storage", lambda: SimpleNamespace(download_bytes=lambda key: b"raw bytes"))
    monkeypatch.setattr(file_parser, "parse_file", lambda b, name: "parsed text content")

    assert ar.fetch_parsed_text("ua_test123") == "parsed text content"
    row = current()
    assert row.parsed_text == "parsed text content"
    assert row.summary
    assert row.parsed_at is not None


def test_a_file_replaced_while_it_is_parsed_keeps_no_text_of_the_old_one(monkeypatch, bind_row, memory_sessions):
    current = bind_row(_make_artifact_row())

    def replaced_meanwhile(_data, _name):
        with memory_sessions() as db:
            db.get(Artifact, "ua_test123").storage_key = "file_versions/ua_test123/v2"
            db.commit()
        return "text of the old version"

    monkeypatch.setattr(storage_mod, "get_storage", lambda: SimpleNamespace(download_bytes=lambda key: b"raw"))
    monkeypatch.setattr(file_parser, "parse_file", replaced_meanwhile)
    ar.fetch_parsed_text("ua_test123")
    assert current().parsed_text is None


@pytest.mark.parametrize(
    ("row_key", "expected"),
    [
        pytest.param("file_versions/gen1/v2", "file_versions/gen1/v2", id="edited_file"),
        pytest.param("artifacts/gen1", "artifacts/gen1.png", id="placeholder_uses_the_registry"),
        pytest.param(None, "artifacts/gen1.png", id="no_row_uses_the_registry"),
    ],
)
def test_the_database_key_wins_over_the_record_of_the_files_creation(monkeypatch, bind_row, row_key, expected):
    from core.workspace.files.artifacts import lookup, refs

    monkeypatch.setattr(lookup, "get_artifact", lambda _id: {"storage_key": "artifacts/gen1.png", "name": "a.png"})
    if row_key is not None:
        bind_row(_make_artifact_row(artifact_id="gen1", storage_key=row_key))
        assert refs.stored_artifact_key("gen1", row_key) == expected
    else:
        bind_row(None)
    assert ar.resolve_artifact_storage("gen1")[0] == expected


def test_fetch_parsed_text_parse_error_records(monkeypatch, bind_row):
    current = bind_row(_make_artifact_row(parsed_text=None))

    def _raise(_key):
        raise StorageError("download", "disk err")

    monkeypatch.setattr(storage_mod, "get_storage", lambda: SimpleNamespace(download_bytes=_raise))
    assert ar.fetch_parsed_text("ua_test123") == ""
    assert "StorageError" in current().parse_error


def test_load_artifact_meta_returns_shape(bind_row):
    row = _make_artifact_row(
        filename="data.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        size_bytes=4096,
        summary="Sheet 1: Employees",
        parsed_text="long parsed content",
    )
    bind_row(row)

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
        pytest.param({"deleted_at": utc_now()}, {}, id="deleted"),
    ],
)
def test_load_artifact_meta_unavailable(bind_row, row_overrides, kwargs):
    bind_row(_make_artifact_row(**row_overrides))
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


@pytest.mark.parametrize("outcome", ["error", "unexpected", "empty"])
def test_a_file_that_cannot_be_parsed_is_not_fetched_on_every_read(monkeypatch, bind_row, outcome):
    current = bind_row(_make_artifact_row(parsed_text=None))
    fetched, clock = [], [1000.0]

    def parse(data, name):
        if outcome == "empty":
            return ""
        raise (RuntimeError if outcome == "error" else KeyError)("parser not configured")

    monkeypatch.setattr(storage_mod, "get_storage",
                        lambda: SimpleNamespace(download_bytes=lambda key: fetched.append(key) or b"raw"))
    monkeypatch.setattr(file_parser, "parse_file", parse)
    monkeypatch.setattr(ar.time, "time", lambda: clock[0])
    assert [ar.fetch_parsed_text("ua_test123") for _ in range(3)] == ["", "", ""]
    assert len(fetched) == 1
    # The settings were fixed: the next try, a minute later, succeeds and clears the note.
    monkeypatch.setattr(file_parser, "parse_file", lambda data, name: "text")
    clock[0] += 61
    assert ar.fetch_parsed_text("ua_test123") == "text"
    assert current().parse_error is None and "parse_failed" not in current().extra_data


def test_an_unreachable_storage_is_asked_again(monkeypatch, bind_row):
    bind_row(_make_artifact_row(parsed_text=None))

    def down(key):
        raise StorageError(operation="download", error="timeout")

    monkeypatch.setattr(storage_mod, "get_storage", lambda: SimpleNamespace(download_bytes=down))
    assert ar.fetch_parsed_text("ua_test123") == ""
    monkeypatch.setattr(storage_mod, "get_storage", lambda: SimpleNamespace(download_bytes=lambda key: b"raw"))
    monkeypatch.setattr(file_parser, "parse_file", lambda data, name: "text")
    assert ar.fetch_parsed_text("ua_test123") == "text"

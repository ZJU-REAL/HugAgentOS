"""The prompt pool stores one row per version, so concurrent saves cannot erase each other."""
from __future__ import annotations


import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.foundation.db.models import ContentBlock
from core.foundation.db.upgrades.prompt_pool_upgrade import create_prompt_pool_tables
from core.workspace.site_content.snapshots import build_prompt_snapshot, import_prompt_snapshot
from core.agent.prompt_pool import kinds as prompt_kinds
from core.agent.prompt_pool import storage as prompt_storage
from core.agent.prompt_pool import versions as prompt_versions
from tests.db_support import share_factory


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'pool.db'}")
    ContentBlock.__table__.create(engine)
    create_prompt_pool_tables(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(prompt_storage, "SessionLocal", factory)
    share_factory(monkeypatch, factory)
    yield factory
    engine.dispose()


def _version(kind: str, vid: str, content: str) -> dict:
    return {"kind": kind, "id": vid, "parts": [{"part_id": "a", "content": content}]}


def test_stale_editor_gets_a_conflict_instead_of_overwriting(sessions):
    prompt_storage.insert_version(_version("system", "draft", "BASE"))
    first = prompt_versions.get_version("system", "draft")
    second = prompt_versions.get_version("system", "draft")

    saved = prompt_versions.upsert_version(
        "system", "draft", parts=[{"part_id": "a", "content": "FIRST"}],
        expected_revision=first["revision"], updated_by="alice",
    )
    assert saved["revision"] == first["revision"] + 1

    with pytest.raises(prompt_storage.PromptVersionConflict) as caught:
        prompt_versions.upsert_version(
            "system", "draft", parts=[{"part_id": "a", "content": "SECOND"}],
            expected_revision=second["revision"], updated_by="bob",
        )
    assert caught.value.current["parts"][0]["content"] == "FIRST"
    assert caught.value.current["updated_by"] == "alice"
    assert prompt_versions.get_version("system", "draft")["parts"][0]["content"] == "FIRST"


def test_saving_a_deleted_version_is_a_conflict_not_a_resurrection(sessions):
    prompt_storage.insert_version(_version("system", "draft", "BASE"))
    loaded = prompt_versions.get_version("system", "draft")
    prompt_versions.delete_version("system", "draft")

    with pytest.raises(prompt_storage.PromptVersionConflict) as caught:
        prompt_versions.upsert_version(
            "system", "draft", parts=[], expected_revision=loaded["revision"]
        )
    assert caught.value.current is None
    assert prompt_versions.get_version("system", "draft") is None


def test_custom_kind_lifecycle(sessions):
    kind = prompt_kinds.create_custom_kind("Notes", "笔记")
    assert kind == {"key": "notes", "label": "笔记"}
    assert prompt_kinds.is_valid_kind("notes")
    assert prompt_versions.get_active_version("notes")["id"] == "default"
    with pytest.raises(ValueError):
        prompt_kinds.create_custom_kind("notes", "again")

    prompt_versions.upsert_version("notes", "v2", parts=[{"part_id": "x", "content": "X"}])
    assert prompt_kinds.delete_custom_kind("notes") is True
    assert not prompt_kinds.is_valid_kind("notes")
    assert prompt_storage.list_versions("notes") == []
    assert "notes" not in prompt_storage.active_map()
    assert prompt_kinds.delete_custom_kind("notes") is False


def test_snapshot_round_trip_keeps_the_legacy_document_shape(sessions):
    prompt_storage.insert_version(_version("system", "default", "S"))
    prompt_storage.insert_version(_version("system", "draft", "D"))
    prompt_kinds.create_custom_kind("notes", "笔记")
    prompt_versions.activate_version("system", "draft")
    with sessions() as db:
        snapshot = build_prompt_snapshot(db)
    pool = snapshot["blocks"]["prompt_versions"]["payload"]
    assert pool["active"] == {"system": "draft", "notes": "default"}
    assert {(v["kind"], v["id"]) for v in pool["versions"]} == {
        ("system", "default"), ("system", "draft"), ("notes", "default"),
    }
    assert pool["custom_kinds"] == [{"key": "notes", "label": "笔记"}]
    assert "prompt_hub" in snapshot["blocks"]

    prompt_versions.upsert_version("system", "extra", parts=[])
    prompt_versions.activate_version("system", "default")
    with sessions() as db:
        result = import_prompt_snapshot(db, snapshot)
    assert set(result["imported"]) == {"prompt_versions", "prompt_hub"}
    assert prompt_versions.get_version("system", "extra") is None
    assert prompt_storage.active_map() == {"system": "draft", "notes": "default"}
    assert prompt_kinds.list_custom_kinds() == [{"key": "notes", "label": "笔记"}]


def test_snapshot_import_without_overwrite_keeps_an_existing_pool(sessions):
    prompt_storage.insert_version(_version("system", "default", "KEEP"))
    snapshot = {"blocks": {"prompt_versions": {"payload": {
        "active": {}, "versions": [_version("system", "default", "IMPORTED")],
    }}}}
    with sessions() as db:
        result = import_prompt_snapshot(db, snapshot, overwrite=False)
    assert result["skipped"] == ["prompt_versions"]
    assert prompt_versions.get_version("system", "default")["parts"][0]["content"] == "KEEP"

"""The prompt pool stores one row per version, so concurrent saves cannot erase each other."""
from __future__ import annotations

from copy import deepcopy

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.db.models import ContentBlock
from core.db.prompt_pool_upgrade import create_prompt_pool_tables, move_prompt_pool_to_rows
from core.files.content.content_blocks import build_prompt_snapshot, import_prompt_snapshot
from core.llm import prompt_kinds, prompt_storage, prompt_versions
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


def test_legacy_document_moves_to_rows_once(sessions):
    legacy = {
        "active": {"system": "v4", "code_exec": "gone", "notes": "default"},
        "versions": [
            {"kind": "system", "id": "v4", "name": "v4 - 标准版", "parts": [
                {"part_id": "system/00_role", "content": "ROLE"},
                {"part_id": "system/90_plan_mode", "content": "PLAN"},
            ], "updated_at": "2026-01-02T03:04:05+00:00"},
            {"kind": "code_exec", "id": "x", "parts": [{"part_id": "p", "content": "OLD"}]},
            {"kind": "code_exec", "id": "x", "parts": [{"part_id": "p", "content": "NEW"}]},
            {"kind": "notes", "id": "default", "parts": []},
            {"kind": "", "id": "broken"},
        ],
        "custom_kinds": [{"key": "notes", "label": "笔记"}],
    }
    with sessions() as db:
        db.add(ContentBlock(id="prompt_versions", payload=deepcopy(legacy)))
        db.commit()
        assert move_prompt_pool_to_rows(db.connection()) == 4
        db.commit()
        assert db.get(ContentBlock, "prompt_versions") is None
        assert move_prompt_pool_to_rows(db.connection()) == 0

        system = prompt_storage.get_version("system", "default", db=db)
        assert system["name"] == "default - 标准系统提示词"
        assert [p["part_id"] for p in system["parts"]] == ["system/00_role"]
        assert system["updated_at"].startswith("2026-01-02T03:04:05")
        plan = prompt_storage.get_version("plan_mode", "default", db=db)
        assert plan["parts"][0]["content"] == "PLAN"
        assert prompt_storage.get_version("code_exec", "x", db=db)["parts"][0]["content"] == "NEW"
        # An activation of a version that never existed is dropped, not invented.
        assert prompt_storage.active_map(db) == {
            "system": "default",
            "plan_mode": "default",
            "notes": "default",
        }
        assert prompt_kinds.list_custom_kinds(db) == [{"key": "notes", "label": "笔记"}]


def test_saving_one_version_keeps_a_concurrent_save_of_another(sessions):
    prompt_storage.insert_version(_version("system", "default", "S0"))
    prompt_storage.insert_version(_version("code_exec", "default", "C0"))

    # Both editors loaded the pool before either saved.
    loaded_system = prompt_versions.get_version("system", "default")
    loaded_code = prompt_versions.get_version("code_exec", "default")
    prompt_versions.upsert_version(
        "system", "default", parts=[{"part_id": "a", "content": "S1"}],
        expected_revision=loaded_system["revision"],
    )
    prompt_versions.upsert_version(
        "code_exec", "default", parts=[{"part_id": "a", "content": "C1"}],
        expected_revision=loaded_code["revision"],
    )
    prompt_versions.activate_version("system", "default")

    assert prompt_versions.get_version("system", "default")["parts"][0]["content"] == "S1"
    assert prompt_versions.get_version("code_exec", "default")["parts"][0]["content"] == "C1"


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


def test_part_edits_to_one_version_merge(sessions):
    prompt_storage.insert_version(
        {"kind": "system", "id": "default", "parts": [
            {"part_id": "a", "content": "A0"}, {"part_id": "b", "content": "B0"},
        ]}
    )
    calls = []

    def edit_a(parts):
        if not calls:
            # Another worker saves part b between this read and this write.
            calls.append(1)
            prompt_versions.mutate_version_parts(
                "system", "default",
                lambda ps: [{**p, "content": "B1"} if p["part_id"] == "b" else p for p in ps],
            )
        return [{**p, "content": "A1"} if p["part_id"] == "a" else p for p in parts]

    prompt_versions.mutate_version_parts("system", "default", edit_a)
    contents = {p["part_id"]: p["content"] for p in prompt_versions.get_version("system", "default")["parts"]}
    assert contents == {"a": "A1", "b": "B1"}


def test_active_version_cannot_be_deleted_and_missing_cannot_be_activated(sessions):
    prompt_storage.insert_version(_version("system", "default", "S"))
    prompt_versions.activate_version("system", "default")
    with pytest.raises(ValueError):
        prompt_versions.delete_version("system", "default")
    with pytest.raises(KeyError):
        prompt_versions.activate_version("system", "missing")
    with pytest.raises(KeyError):
        prompt_versions.delete_version("system", "missing")
    assert prompt_storage.active_map() == {"system": "default"}


def test_creating_an_existing_version_is_refused(sessions):
    prompt_storage.insert_version(_version("system", "draft", "S"))
    with pytest.raises(prompt_storage.PromptVersionExists):
        prompt_storage.insert_version(_version("system", "draft", "OTHER"))
    assert prompt_storage.insert_version_if_absent(_version("system", "draft", "OTHER")) is False
    assert prompt_versions.get_version("system", "draft")["parts"][0]["content"] == "S"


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


def test_seed_is_idempotent_and_keeps_admin_edits(sessions):
    first = prompt_versions.seed_from_filesystem()
    assert "system/default" in first["added"]
    prompt_versions.mutate_version_parts(
        "system", "default",
        lambda parts: [{**parts[0], "content": "ADMIN"}] + parts[1:],
    )
    second = prompt_versions.seed_from_filesystem()
    assert second["added"] == []
    assert prompt_versions.get_active_version("system")["parts"][0]["content"] == "ADMIN"

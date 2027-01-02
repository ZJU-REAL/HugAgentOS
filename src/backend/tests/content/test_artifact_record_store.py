"""生成物登记表：一条记录一个文件，读写代价与装机规模无关。"""

import json

import pytest
from core.workspace.files.artifacts import lookup, store


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    # Every other path derives from _STORE_DIR, so this one patch is the whole redirect.
    monkeypatch.setattr(store, "_STORE_DIR", tmp_path)
    monkeypatch.setattr(store.process_state(), "known_buckets", set())
    monkeypatch.setenv("STORAGE_TYPE", "local")
    return tmp_path


def _item(file_id):
    return {"file_id": file_id, "storage_key": f"artifacts/{file_id}.docx", "metadata": {}}


def test_one_write_touches_one_file(store_dir):
    store.write_record(_item("aa11"))
    first = store._record_path("aa11")
    before = first.stat().st_mtime_ns
    # 写第二条不得改动第一条所在的文件——这正是"整本重写"要根治的地方
    store.write_record(_item("bb22"))
    assert first.stat().st_mtime_ns == before
    assert lookup.get_artifact("bb22")["storage_key"] == "artifacts/bb22.docx"
    assert lookup.get_artifact("nope") is None and lookup.get_artifact("") is None


def test_migration_is_complete_idempotent_and_resumable(store_dir):
    index = store_dir / "index.json"
    index.write_text(json.dumps({"files": {f"id{i}": _item(f"id{i}") for i in range(5)}}))
    store.write_record(_item("id0"))  # 模拟上一轮迁移中断：已经写出去 1 条
    assert store.migrate_legacy_index() == 4
    assert store.migrate_legacy_index() == 0
    for i in range(5):
        assert lookup.get_artifact(f"id{i}")["storage_key"] == f"artifacts/id{i}.docx"
    # 旧文件留档而不是删掉，迁移出问题时还能回头核对
    assert (store_dir / "index.json.migrated").exists() and not index.exists()


def test_unreadable_files_are_neither_served_nor_marked_migrated(store_dir):
    index = store_dir / "index.json"
    index.write_text("{ not json", encoding="utf-8")
    assert store.migrate_legacy_index() == 0
    # 读不懂就不许当成"迁移完了"，否则记录就真丢了
    assert index.exists() and not (store_dir / "index.json.migrated").exists()

    store.write_record(_item("dd44"))
    store._record_path("dd44").write_text('{"file_id": "dd44", "sto', encoding="utf-8")
    assert lookup.get_artifact("dd44") is None

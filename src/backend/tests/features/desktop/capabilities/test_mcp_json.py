"""mcp.json：单写入者、按内容比对的并发写、损坏不重置、local 区校验、managed 投影、凭据事务。"""

from __future__ import annotations

import json

import pytest
from features.desktop.capabilities import credentials, mcp_json


@pytest.fixture(autouse=True)
def _mem_store(monkeypatch, caps_root):
    monkeypatch.setenv("HUGAGENT_CREDENTIAL_BACKEND", "memory")
    credentials._memory_store.clear()
    yield
    credentials._memory_store.clear()


def test_empty_then_write_and_generation_conflict(caps_root):
    doc = mcp_json.load()
    assert doc.generation == 0 and doc.local == {} and doc.managed == {}
    doc.local["files"] = mcp_json._validate_local_server(
        "files", {"transport": "stdio", "command": "python"}
    )
    written = mcp_json.write(doc, expected_generation=0)
    assert written.generation == 1 and (caps_root / "mcp.json").exists()
    stale = mcp_json.McpJson(generation=0)
    with pytest.raises(mcp_json.McpJsonConflict):
        mcp_json.write(stale, expected_generation=0)
    on_disk = json.loads((caps_root / "mcp.json").read_text())
    assert (
        on_disk["schemaVersion"] == 2
        and on_disk["local"]["servers"]["files"]["command"] == "python"
    )


def test_corrupt_file_is_reported_and_never_replaced(caps_root):
    caps_root.mkdir(parents=True, exist_ok=True)
    path = caps_root / "mcp.json"
    path.write_text("{not json")
    with pytest.raises(mcp_json.McpJsonCorrupt):
        mcp_json.load()
    assert path.read_text() == "{not json"


def test_local_server_validation_rejects_inline_headers_and_bad_transports():
    with pytest.raises(mcp_json.McpJsonError):
        mcp_json._validate_local_server(
            "x", {"transport": "sse", "url": "https://a", "headers": {"k": "v"}}
        )
    with pytest.raises(mcp_json.McpJsonError):
        mcp_json._validate_local_server("x", {"transport": "grpc"})
    with pytest.raises(mcp_json.McpJsonError):
        mcp_json._validate_local_server("x", {"transport": "streamable_http", "url": "ftp://a"})
    with pytest.raises(ValueError):
        mcp_json._validate_local_server("../x", {"transport": "stdio", "command": "a"})


def test_managed_projection_preserves_local_and_enable_flags(caps_root):
    mcp_json.upsert_local_server(
        "files", {"transport": "stdio", "command": "python", "args": ["-m", "x"]}
    )
    servers = [
        {
            "server_id": "internet_search",
            "component": "internet_search",
            "schema_hash": "h1",
            "display_name": "搜索",
        },
        {"server_id": "kb", "component": "kb", "schema_hash": "h2"},
    ]
    mcp_json.project_managed_profile(
        "p_1", cloud_instance_id="cloud.example", catalog_revision="rev-1", servers=servers
    )
    mcp_json.set_managed_enabled("p_1", "kb", False)
    # re-projection with a new revision keeps the user's enable flag and the local scope
    mcp_json.project_managed_profile(
        "p_1", cloud_instance_id="cloud.example", catalog_revision="rev-2", servers=servers
    )
    doc = mcp_json.load()
    assert doc.local["files"]["args"] == ["-m", "x"]
    assert doc.managed["p_1"]["catalogRevision"] == "rev-2"
    assert mcp_json.managed_enabled("p_1") == {"internet_search": True, "kb": False}
    assert (
        doc.managed["p_1"]["servers"]["internet_search"]["resourceRef"]["issuer"] == "cloud.example"
    )
    assert "url" not in json.dumps(doc.managed)  # no upstream address ever lands here


def add_http(secret="test-one"):
    return mcp_json.upsert_local_server(
        "service",
        {"transport": "streamable_http", "url": "https://example.invalid/mcp"},
        secret_headers={"Authorization": secret},
    )


def fail_replace(*_args):
    raise OSError("injected atomic replacement failure")


def test_external_edit_without_generation_change_is_preserved(caps_root):
    add_http()
    stale = mcp_json.load()
    path = caps_root / "mcp.json"
    manual = json.loads(path.read_text())
    manual["local"]["servers"]["manual"] = {"transport": "stdio", "command": "python"}
    manual["user_extension"] = {"preserve": True}
    raw = json.dumps(manual, indent=4) + "\n"
    path.write_text(raw)
    stale.managed["p_one"] = {"servers": {}}
    with pytest.raises(mcp_json.McpJsonConflict, match="content"):
        mcp_json.write(stale, expected_generation=stale.generation)
    assert path.read_text() == raw


@pytest.mark.parametrize(
    "change", [lambda: add_http("test-two"), lambda: mcp_json.remove_local_server("service")]
)
def test_write_failure_keeps_old_secret(caps_root, monkeypatch, change):
    add_http()
    before = dict(credentials._memory_store)
    original = (caps_root / "mcp.json").read_bytes()
    monkeypatch.setattr(mcp_json.os, "replace", fail_replace)
    with pytest.raises(OSError):
        change()
    assert credentials._memory_store == before
    assert (caps_root / "mcp.json").read_bytes() == original
    assert mcp_json.local_server_configs()["service"]["headers"] == {"Authorization": "test-one"}


def test_config_edit_without_new_secret_keeps_existing_reference(caps_root):
    before = add_http()
    ref = before.local["service"]["credentialRef"]
    doc = mcp_json.upsert_local_server(
        "service",
        {"transport": "streamable_http", "url": "https://example.invalid/changed"},
        expected_generation=before.generation,
        expected_digest=before.digest,
    )
    assert doc.local["service"]["credentialRef"] == ref
    assert mcp_json.local_server_configs()["service"]["headers"] == {"Authorization": "test-one"}


def test_explicit_stale_digest_rejects_before_secret_changes(caps_root):
    stale = add_http()
    mcp_json.upsert_local_server("manual", {"transport": "stdio", "command": "python"})
    current = mcp_json.load()
    before = dict(credentials._memory_store)
    original = (caps_root / "mcp.json").read_bytes()
    with pytest.raises(mcp_json.McpJsonConflict, match="content"):
        mcp_json.upsert_local_server(
            "service",
            {"transport": "streamable_http", "url": "https://example.invalid/changed"},
            secret_headers={"Authorization": "test-two"},
            expected_generation=current.generation,
            expected_digest=stale.digest,
        )
    assert credentials._memory_store == before
    assert (caps_root / "mcp.json").read_bytes() == original
    with pytest.raises(mcp_json.McpJsonConflict):
        mcp_json.remove_local_server(
            "service", expected_generation=current.generation, expected_digest=stale.digest
        )


def test_successful_replacement_cleans_old_secret_only_after_commit(caps_root):
    old_ref = add_http().local["service"]["credentialRef"]
    assert "test-one" not in (caps_root / "mcp.json").read_text()  # only a reference is written
    new_ref = add_http("test-two").local["service"]["credentialRef"]
    assert old_ref != new_ref
    assert credentials.load_secret(old_ref) is None
    assert credentials.load_headers(new_ref) == {"Authorization": "test-two"}
    assert mcp_json.remove_local_server("service")
    assert credentials.load_secret(new_ref) is None


def test_removing_one_of_two_servers_preserves_shared_credential(caps_root):
    ref = add_http().local["service"]["credentialRef"]
    mcp_json.upsert_local_server(
        "other",
        {
            "transport": "streamable_http",
            "url": "https://example.invalid/other",
            "credentialRef": ref,
        },
    )
    assert mcp_json.remove_local_server("service")
    assert credentials.load_headers(ref) == {"Authorization": "test-one"}
    assert mcp_json.local_server_configs()["other"]["headers"] == {"Authorization": "test-one"}


def test_external_edit_while_temp_file_is_written_is_preserved(caps_root, monkeypatch):
    stale = add_http()
    path = caps_root / "mcp.json"
    original = json.loads(path.read_text())
    original["external_extension"] = "edited during save"
    edited = json.dumps(original) + "\n"
    fsync = mcp_json.os.fsync

    def edit_on_flush(fd):
        fsync(fd)
        path.write_text(edited)

    monkeypatch.setattr(mcp_json.os, "fsync", edit_on_flush)
    with pytest.raises(mcp_json.McpJsonConflict, match="content"):
        mcp_json.write(stale, expected_generation=stale.generation)
    assert path.read_text() == edited
    assert not list(caps_root.glob(".mcp.json.*.tmp"))

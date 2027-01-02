"""The catalog is rebuilt only when a source changes; repository defaults are built once."""

from __future__ import annotations

import json
import os

import core.capabilities.catalog.switches as cat
import pytest
from core.capabilities.catalog import loader


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    monkeypatch.setenv("STORAGE_TYPE", "local")
    monkeypatch.setattr(loader, "_CATALOG_PATH", path)
    revision = {"value": "r1"}
    monkeypatch.setattr(
        "core.foundation.db.revisions.capability_revision.current_revision", lambda: revision["value"]
    )
    builds = []
    real = loader._static_catalog

    def counting(defaults, *, file_present):
        builds.append(file_present)
        return real(defaults, file_present=file_present)

    monkeypatch.setattr(loader, "_static_catalog", counting)
    loader.invalidate_catalog_cache()
    loader.write_catalog(loader._repository_defaults()[0])
    cat.get_enabled_ids("mcp")  # the first turn derives it
    builds.clear()
    yield path, revision, builds
    loader.invalidate_catalog_cache()


def test_turns_read_the_cached_catalog_until_a_source_changes(catalog):
    path, revision, builds = catalog
    for _ in range(5):  # five turns, however far apart
        cat.get_enabled_ids("mcp")
        cat.get_enabled_ids("skills")
    assert builds == []

    revision["value"] = "r2"  # another worker changed a capability
    cat.get_enabled_ids("mcp")
    assert len(builds) == 1

    data = json.loads(path.read_text(encoding="utf-8"))
    data["mcp"][0]["enabled"] = not data["mcp"][0]["enabled"]
    path.write_text(json.dumps(data), encoding="utf-8")
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))  # another worker's file write
    assert (data["mcp"][0]["id"] in cat.get_enabled_ids("mcp")) is data["mcp"][0]["enabled"]
    assert len(builds) == 2


def test_repository_defaults_are_built_once_per_process(catalog, monkeypatch):
    _, revision, _ = catalog
    monkeypatch.setattr(loader, "_kept_defaults", None)
    calls = []
    real = loader._load_builtin_skill_metadata
    monkeypatch.setattr(
        loader, "_load_builtin_skill_metadata", lambda: calls.append(1) or real()
    )
    for value in ("a", "b", "c"):
        revision["value"] = value
        loader.shared_catalog(include_runtime_details=False)
    assert calls == [1]
    loader.load_catalog(include_runtime_details=False)["mcp"][0]["config"].clear()
    assert loader._repository_defaults()[0]["mcp"][0]["config"]


def test_a_legacy_file_is_read_as_is_and_rewritten_only_by_an_administrator(catalog):
    """Reads never write the file (concurrent first readers cannot race a rewrite)."""
    path, _, _ = catalog
    legacy = json.dumps(
        {"router_strategy": {"enabled": True}, "mcp_server": {"internet_search": {"enabled": False}}}
    )
    path.write_text(legacy, encoding="utf-8")
    assert "internet_search" not in cat.get_enabled_ids("mcp")
    assert path.read_text(encoding="utf-8") == legacy

    cat.set_enabled("mcp", "internet_search", True)
    assert cat.is_enabled("mcp", "internet_search") is True
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert set(stored) >= {"skills", "agents", "mcp", "kb"} and "router_strategy" not in stored
    assert next(i for i in stored["mcp"] if i["id"] == "internet_search")["enabled"] is True
    with pytest.raises(ValueError):
        cat.set_enabled("unsupported", "x", True)


def test_a_catalog_built_from_degraded_defaults_is_not_cached(catalog, monkeypatch):
    """No source change is needed to heal: the next read rebuilds the catalog."""
    _, revision, _ = catalog
    monkeypatch.setattr(loader, "_kept_defaults", None)
    loader.invalidate_catalog_cache()
    complete_ids = {item["id"] for item in loader._build_repository_defaults()[0]["skills"]}
    real = loader._load_builtin_skill_metadata
    outcomes = iter([False, True])  # unreadable for the first read

    def flaky():
        metadata, _ = real()
        return (metadata[1:], False) if not next(outcomes) else (metadata, True)

    monkeypatch.setattr(loader, "_load_builtin_skill_metadata", flaky)

    degraded = loader.shared_catalog(include_runtime_details=False)["skills"]
    assert {item["id"] for item in degraded} != complete_ids
    healed = loader.shared_catalog(include_runtime_details=False)["skills"]  # same source key
    assert {item["id"] for item in healed} == complete_ids
    assert loader.shared_catalog(include_runtime_details=False)["skills"] is healed  # now cached

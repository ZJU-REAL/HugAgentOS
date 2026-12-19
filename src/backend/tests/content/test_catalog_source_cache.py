"""The catalog is rebuilt only when a source changes; repository defaults are built once."""

from __future__ import annotations

import json
import os

import pytest

import core.capabilities.catalog.api as cat
from core.capabilities.catalog import common as catalog_common
from core.capabilities.catalog import loader


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    monkeypatch.setenv("STORAGE_TYPE", "local")
    monkeypatch.setattr(catalog_common, "CATALOG_PATH", path)
    revision = {"value": "r1"}
    monkeypatch.setattr(
        "core.db.capability_revision.current_revision", lambda: revision["value"]
    )
    builds = []
    real = loader._static_catalog

    def counting(file_present):
        builds.append(file_present)
        return real(file_present)

    monkeypatch.setattr(loader, "_static_catalog", counting)
    loader.invalidate_catalog_cache()
    cat.ensure_default_catalog()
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
    monkeypatch.setattr(loader.process_state(), "REPOSITORY_DEFAULTS", None)
    calls = []
    real = loader._load_builtin_skill_metadata
    monkeypatch.setattr(
        loader, "_load_builtin_skill_metadata", lambda: calls.append(1) or real()
    )
    for value in ("a", "b", "c"):
        revision["value"] = value
        loader.shared_catalog(include_runtime_details=False)
    assert calls == [1]
    first = loader._default_catalog()
    first["mcp"].clear()
    assert loader._default_catalog()["mcp"]


def test_defaults_built_while_a_source_was_unreadable_are_not_kept(catalog, monkeypatch):
    """A transient SKILL.md read failure must not freeze a degraded default list."""
    _, revision, _ = catalog
    monkeypatch.setattr(loader.process_state(), "REPOSITORY_DEFAULTS", None)
    complete_ids = {item["id"] for item in loader._build_repository_defaults()[0]["skills"]}
    real = loader._load_builtin_skill_metadata
    outcomes = iter([False, True, True])
    calls = []

    def flaky():
        calls.append(1)
        metadata, _ = real()
        return (metadata[1:], False) if not next(outcomes) else (metadata, True)

    monkeypatch.setattr(loader, "_load_builtin_skill_metadata", flaky)

    revision["value"] = "degraded"
    loader.shared_catalog(include_runtime_details=False)
    revision["value"] = "recovered"
    skills = loader.shared_catalog(include_runtime_details=False)["skills"]
    assert {item["id"] for item in skills} == complete_ids
    revision["value"] = "steady"
    loader.shared_catalog(include_runtime_details=False)
    assert len(calls) == 2  # rebuilt once after the failure, then kept


def test_a_legacy_file_is_read_in_the_current_shape_without_rewriting_it(catalog):
    """Reads never write the file (concurrent first readers cannot race a rewrite)."""
    path, _, _ = catalog
    legacy = json.dumps({"mcp_server": {"internet_search": {"enabled": False}}})
    path.write_text(legacy, encoding="utf-8")
    assert "internet_search" not in cat.get_enabled_ids("mcp")
    assert path.read_text(encoding="utf-8") == legacy


def test_an_administrator_write_persists_a_legacy_file_in_the_current_shape(catalog):
    path, _, _ = catalog
    path.write_text(
        json.dumps({"mcp_server": {"internet_search": {"enabled": False}}}), encoding="utf-8"
    )
    loader._write_catalog(cat.load_catalog(include_runtime_details=False))
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert set(stored) >= {"skills", "agents", "mcp", "kb"}
    item = next(i for i in stored["mcp"] if i["id"] == "internet_search")
    assert item["enabled"] is False


def test_a_catalog_built_from_degraded_defaults_is_not_cached(catalog, monkeypatch):
    """No source change is needed to heal: the next read rebuilds the catalog."""
    _, revision, _ = catalog
    monkeypatch.setattr(loader.process_state(), "REPOSITORY_DEFAULTS", None)
    loader.invalidate_catalog_cache()
    complete_ids = {item["id"] for item in loader._build_repository_defaults()[0]["skills"]}
    real = loader._load_builtin_skill_metadata
    outcomes = iter([False, False, True])  # unreadable for the whole first read

    def flaky():
        metadata, _ = real()
        return (metadata[1:], False) if not next(outcomes) else (metadata, True)

    monkeypatch.setattr(loader, "_load_builtin_skill_metadata", flaky)

    degraded = loader.shared_catalog(include_runtime_details=False)["skills"]
    assert {item["id"] for item in degraded} != complete_ids
    healed = loader.shared_catalog(include_runtime_details=False)["skills"]  # same source key
    assert {item["id"] for item in healed} == complete_ids
    assert loader.shared_catalog(include_runtime_details=False)["skills"] is healed  # now cached

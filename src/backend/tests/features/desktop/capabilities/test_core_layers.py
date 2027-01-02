"""P0: paths, refs, links, archive safety, store, index, resolver, view."""

from __future__ import annotations

from pathlib import Path

import pytest
from core.capabilities import archive as archive
from core.foundation.infra.host_os import directory_links as junction
from features.desktop.capabilities import paths
from features.desktop.capabilities import store
from features.desktop.capabilities import view
from core.foundation.harness.capability_errors import IntegrityFailed
from features.desktop.capabilities.resolver import Candidate, resolve
from tests.features.desktop.capabilities._cloud_identity import zip_files


def test_kind_roots_and_segments(caps_root):
    assert paths.kind_root("skill") == caps_root / "skills"
    assert (
        paths.component_dir("plugin", "local", "x", "r1")
        == caps_root / "plugins" / "local" / "x" / "r1"
    )
    assert paths.mcp_json_path() == caps_root / "mcp.json"
    for bad in ("", "..", "a/b", "a\\b", ".hidden", "CON", "nul.txt", "a b"):
        with pytest.raises(ValueError):
            paths.safe_segment(bad)
    assert paths.revision_for_hash("ab" * 32) == "abababababab"


def test_link_refuses_targets_outside_roots_and_real_dirs(tmp_path):
    inside = tmp_path / "store" / "a"
    inside.mkdir(parents=True)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    with pytest.raises(junction.LinkTargetOutsideRoot):
        junction.create_directory_link(
            tmp_path / "v" / "a", outside, allowed_roots=[tmp_path / "store"]
        )
    real = tmp_path / "v" / "real"
    real.mkdir(parents=True)
    with pytest.raises(junction.LinkError):
        junction.ensure_directory_link(real, inside, allowed_roots=[tmp_path / "store"])
    with pytest.raises(junction.LinkError):
        junction.remove_directory_link(real)
    assert real.is_dir()


@pytest.mark.parametrize(
    "name",
    ["../x", "/abs", "C:evil", "a:stream", "a\\b", "//unc/share", "CON/x", "a/../../b"],
)
def test_archive_rejects_unsafe_members(name):
    with pytest.raises(IntegrityFailed):
        archive.inspect_zip(zip_files({name: "x", "SKILL.md": "s"}))


def test_archive_rejects_case_collisions_and_strips_root(tmp_path):
    with pytest.raises(IntegrityFailed):
        archive.inspect_zip(zip_files({"A.txt": "1", "a.txt": "2"}))
    package = zip_files({"SKILL.md": "s", "scripts/a.py": "p", ".hidden/x": "h"}, prefix="my-skill")
    out = tmp_path / "out"
    assert sorted(archive.extract_zip(package, out)) == [".hidden/x", "SKILL.md", "scripts/a.py"]
    assert (out / "scripts" / "a.py").read_text() == "p"


def test_store_publishes_immutable_revisions(caps_root):
    comp = store.write_from_zip(
        "skill", "p_1", "word", "r1", zip_files({"SKILL.md": "v1"}, prefix="word")
    )
    assert comp.path == caps_root / "skills" / "p_1" / "word" / "r1"
    assert comp.entry_file.read_text() == "v1"
    assert store.inventory(comp) == ["SKILL.md"]
    # same revision again is a no-op, content stays what was first published
    store.write_from_zip(
        "skill", "p_1", "word", "r1", zip_files({"SKILL.md": "tampered"}, prefix="word")
    )
    assert comp.entry_file.read_text() == "v1"
    store.write_from_files("skill", "local", "word", "r9", {"SKILL.md": "local"})
    assert {(c.profile, c.key, c.revision) for c in store.iter_components("skill")} == {
        ("p_1", "word", "r1"),
        ("local", "word", "r9"),
    }
    with pytest.raises(IntegrityFailed):
        store.write_from_files("skill", "local", "bad", "r1", {"README.md": "no entry"})
    assert not any(paths.staging_root("skill").iterdir())
    assert store.remove_key("skill", "p_1", "word") == 1
    assert store.get("skill", "p_1", "word", "r1") is None


def _cand(iid, name, profile, *, path="p", usable=True, account=False, h=None, source="cloud"):
    return Candidate(
        install_id=iid,
        runtime_name=name,
        kind="skill",
        profile=profile,
        source=source,
        path=Path(path) if path else None,
        usable=usable,
        account_level=account,
        content_hash=h,
    )


def test_resolver_order_preference_request_account_global():
    builtin = _cand("skill:builtin:x", "x", "builtin", account=False, h="1", source="builtin")
    cloud = _cand("skill:p_1:x", "x", "p_1", account=True, h="2")
    local = _cand("skill:local:x", "x", "local", account=True, h="3", source="local")

    r = resolve("skill", [builtin, cloud])
    assert r.chosen["x"] is cloud and r.reasons["x"] == "account_unique"
    assert r.shadowed["x"] == [builtin]

    r = resolve("skill", [builtin, cloud, local])
    assert "x" in r.conflicts and r.reasons["x"] == "account_conflict"

    r = resolve("skill", [builtin, cloud, local], preferences={"x": local.install_id})
    assert r.chosen["x"] is local and r.reasons["x"] == "preference"

    r = resolve("skill", [builtin, cloud, local], requested={cloud.install_id})
    assert r.chosen["x"] is cloud and r.reasons["x"] == "requested"

    r = resolve("skill", [builtin])
    assert r.chosen["x"] is builtin and r.reasons["x"] == "global_unique"

    pending = _cand("skill:p_1:x", "x", "p_1", path=None, usable=False, account=True)
    r = resolve("skill", [builtin, pending])
    assert r.chosen["x"] is builtin  # not-yet-downloaded cloud copy never blocks the shipped one

    r = resolve("skill", [builtin, pending], preferences={"x": pending.install_id})
    assert "x" not in r.chosen and r.reasons["x"] == "preferred_not_ready"


def test_resolver_identical_content_is_not_a_conflict():
    a = _cand("skill:builtin:x", "x", "builtin", account=False, h="same", source="builtin")
    b = _cand("skill:p_1:x", "x", "p_1", account=True, h="same")
    c = _cand("skill:local:x", "x", "local", account=True, h="same", source="local")
    r = resolve("skill", [a, b, c])
    assert r.chosen["x"] is c and r.reasons["x"] == "account_identical"
    r = resolve("skill", [a, _cand("skill:p_2:x", "x", "p_2", h="same")])
    assert r.chosen["x"].profile == "p_2" and r.reasons["x"] == "global_identical"


def test_view_builder_links_relinks_removes_and_blocks(tmp_path):
    store_root = tmp_path / "store"
    for name in ("a1", "a2", "b1"):
        (store_root / name).mkdir(parents=True)
    view_dir = tmp_path / "view"
    (view_dir / "real").mkdir(parents=True)  # legacy user data
    (view_dir / "stray.txt").write_text("x")

    r = view.build_view(
        view_dir, {"a": store_root / "a1", "b": store_root / "b1"}, allowed_roots=[store_root]
    )
    assert r.linked == ["a", "b"] and r.foreign == ["real"] and not r.blocked
    assert junction.is_directory_link(view_dir / "a")
    assert view.link_targets(view_dir) == {
        "a": (store_root / "a1").resolve(),
        "b": (store_root / "b1").resolve(),
    }

    r = view.build_view(
        view_dir, {"a": store_root / "a2", "real": store_root / "b1"}, allowed_roots=[store_root]
    )
    assert r.relinked == ["a"] and r.removed == ["b"]
    assert (
        "real" in r.blocked
        and (view_dir / "real").is_dir()
        and not junction.is_directory_link(view_dir / "real")
    )
    assert (view_dir / "stray.txt").exists()

    r = view.build_view(view_dir, {"a": tmp_path / "outside"}, allowed_roots=[store_root])
    assert "a" in r.blocked  # nonexistent / outside target reported, not copied

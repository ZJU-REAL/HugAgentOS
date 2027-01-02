"""Stored package files stay inside their root and retain portable file names."""
from features.desktop.capabilities import skill_hashes

import io
import stat
import zipfile
import pytest
from core.capabilities import archive as archive
from core.foundation.infra.host_os import directory_links as junction
from features.desktop.capabilities import store
from core.foundation.harness.capability_errors import IntegrityFailed


@pytest.mark.parametrize("current", ["inside", "outside"])
def test_link_never_points_outside_allowed_roots(tmp_path, current):
    root, outside = tmp_path / "root", tmp_path / "other"
    good = root / "good"
    good.mkdir(parents=True)
    outside.mkdir()
    link = root / "view"
    original = good if current == "inside" else outside
    link.symlink_to(original, target_is_directory=True)
    with pytest.raises(junction.LinkTargetOutsideRoot):
        junction.ensure_directory_link(link, outside, allowed_roots=[root])
    assert link.is_symlink() and link.resolve() == original.resolve()


@pytest.mark.parametrize("level", ["skills", "skills/local", "skills/local/item"])
def test_store_rejects_redirected_parent(tmp_path, monkeypatch, level):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "other"
    outside.mkdir()
    link = root / level
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(root))
    with pytest.raises(IntegrityFailed):
        store.write_from_files("skill", "local", "item", "a" * 12, {"SKILL.md": "content"})
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    "files",
    [
        {"SKILL.md": "x", "A.py": "1", "a.py": "2"},
        {"SKILL.md": "x", "Dir/a": "1", "dir/b": "2"},
        {"SKILL.md": "x", "a": "1", "a/b": "2"},
        {"SKILL.md": "x", "a/../b": "1"},
        {"SKILL.md": "x", "a.": "1"},
    ],
)
def test_file_map_rejects_nonportable_collisions(tmp_path, files):
    with pytest.raises(IntegrityFailed):
        archive.write_files(tmp_path / "files", files)


@pytest.mark.parametrize("member", ["link", "SKILL.md"], ids=["directory_link", "duplicate"])
def test_unsafe_zip_member_is_rejected(tmp_path, member):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("SKILL.md", "x")
        info = zipfile.ZipInfo(member)
        if member == "link":
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(info, "other")
    with pytest.raises(IntegrityFailed):
        archive.extract_zip(buf.getvalue(), tmp_path / "files")


def test_iter_files_rejects_linked_content(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("text")
    (root / "linked.txt").symlink_to(outside)
    with pytest.raises(IntegrityFailed):
        list(archive.iter_files(root))


def test_hash_detects_change_to_file_older_than_newest(tmp_path):
    import os
    from features.desktop.capabilities.skill_hashes import skill_dir_hash

    root = tmp_path / "package"
    archive.write_files(root, {"SKILL.md": "old", "newer.txt": "unchanged"})
    os.utime(root / "SKILL.md", ns=(1_000_000_000, 1_000_000_000))
    os.utime(root / "newer.txt", ns=(9_000_000_000, 9_000_000_000))
    before = skill_dir_hash(root)
    (root / "SKILL.md").write_text("new")
    os.utime(root / "SKILL.md", ns=(2_000_000_000, 2_000_000_000))
    assert skill_dir_hash(root) != before


def test_fresh_hash_reads_bytes_even_with_unchanged_signature(tmp_path, monkeypatch):

    root = tmp_path / "package"
    archive.write_files(root, {"SKILL.md": "old"})
    entries = list(archive.iter_file_stats(root))
    monkeypatch.setattr(archive, "iter_file_stats", lambda _path: entries)
    before = skill_hashes.skill_dir_hash(root, fresh=True)
    (root / "SKILL.md").write_text("new")
    assert skill_hashes.skill_dir_hash(root, fresh=True) != before


@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows extended path regression")
def test_skill_hash_reads_long_windows_paths(tmp_path):
    from features.desktop.capabilities.skill_hashes import skill_dir_hash

    root = tmp_path / "long-package"
    while len(str(root)) < 275:
        root /= "nested-package-directory"
    native_root = junction.native_path(root)
    native_root.mkdir(parents=True)
    (native_root / "SKILL.md").write_text("old")
    before = skill_dir_hash(root, fresh=True)
    (native_root / "SKILL.md").write_text("new")
    assert skill_dir_hash(root, fresh=True) != before

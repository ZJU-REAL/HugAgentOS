"""Ticket #04: local-project workspace mounting + real-folder listing.

Pure filesystem unit tests using tmp dirs. Edition-agnostic shared module, so it
runs directly in the main tree.
"""

from __future__ import annotations

import os

import pytest
import core.workspace.sandbox.path_rules.local_projects as lm

def _link(slug, folder, ws):
    return lm.ensure_local_project_link(slug, str(folder), workspace_root=str(ws))


def test_ensure_link_creates_reuses_and_repoints_the_symlink(tmp_path):
    ws, first, second = (tmp_path / name for name in ("ws", "p1", "p2"))
    first.mkdir()
    second.mkdir()
    for real in (first, first, second):
        link = _link("myproj", real, ws)
        assert link == str(ws / "local" / "myproj")
        assert os.path.islink(link) or lm._is_junction(link)
        assert os.path.realpath(link) == os.path.realpath(real)
    with pytest.raises(ValueError):
        _link("myproj", tmp_path / "nope", ws)


def test_list_local_files_skips_noise_and_lists_relative(tmp_path):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "main.py").write_text("x")
    (root / "README.md").write_text("hi")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("noise")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "dep.js").write_text("noise")
    (root / ".env").write_text("secret")
    items = lm.list_local_files(str(root))
    paths = sorted(i["path"] for i in items)
    # paths are normalized to POSIX separators on every platform
    assert paths == ["README.md", "src/main.py"]
    assert all(i["mtime"] for i in items)


def test_list_local_files_respects_limit_and_a_missing_directory(tmp_path):
    for i in range(10):
        (tmp_path / f"f{i}.txt").write_text("x")
    assert len(lm.list_local_files(str(tmp_path), limit=3)) == 3
    assert lm.list_local_files(str(tmp_path / "missing")) == []


def test_ordinary_directory_is_never_replaced(tmp_path):
    occupied = tmp_path / "ws" / "local" / "occupied"
    occupied.mkdir(parents=True)
    target = tmp_path / "target"
    target.mkdir()
    with pytest.raises(ValueError):
        _link("occupied", target, tmp_path / "ws")
    assert occupied.is_dir() and not occupied.is_symlink()


@pytest.mark.skipif(os.name != "nt", reason="requires a real Windows junction")
def test_windows_junction_reuse_and_retarget(tmp_path, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError("symlink privilege unavailable")
    monkeypatch.setattr(lm.os, "symlink", denied)
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "keep.txt").write_text("first")
    (second / "keep.txt").write_text("second")
    ws = tmp_path / "ws"
    link = lm.ensure_local_project_link("project", str(first), workspace_root=str(ws))
    try:
        assert lm._is_junction(link)
        assert lm.ensure_local_project_link("project", str(first), workspace_root=str(ws)) == link
        assert lm.ensure_local_project_link("project", str(second), workspace_root=str(ws)) == link
        assert (ws / "local" / "project" / "keep.txt").read_text() == "second"
    finally:
        os.rmdir(link)
    assert not os.path.lexists(link)
    assert (first / "keep.txt").read_text() == "first"
    assert (second / "keep.txt").read_text() == "second"

"""Continuation must avoid rescanning completed subtrees."""

import base64
import hashlib
import json

import pytest
from core.agent.tools.files import glob_scan


def test_cursor_visits_each_file_once_without_reopening_finished_subtrees(tmp_path, monkeypatch):
    for folder in ("a", "b", "c"):
        (tmp_path / folder).mkdir()
        for name in ("one.txt", "two.txt"):
            (tmp_path / folder / name).write_text(name)
    first = glob_scan.scan(str(tmp_path), "**/*.txt", 2)
    assert first["has_more"]
    visits, original = [], glob_scan.os.scandir
    monkeypatch.setattr(
        glob_scan.os, "scandir", lambda path: visits.append(str(path)) or original(path)
    )
    second = glob_scan.scan(str(tmp_path), "**/*.txt", 2, first["next_cursor"])
    third = glob_scan.scan(str(tmp_path), "**/*.txt", 2, second["next_cursor"])
    assert str(tmp_path / "a") not in visits[visits.index(str(tmp_path), 1) :]
    files = first["filenames"] + second["filenames"] + third["filenames"]
    assert len(set(files)) == third["total"] == 6 and third["next_cursor"] is None


def test_matching_names_and_live_changes(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    for path in (tmp_path / "root.txt", sub / "line\nbreak.txt"):
        path.write_text("")
    (tmp_path / "link").symlink_to(sub, target_is_directory=True)
    assert glob_scan.scan(str(tmp_path), "*.txt")["num_files"] == 1
    assert glob_scan.scan(str(tmp_path), "**/*.txt")["num_files"] == 2
    cursor = glob_scan.scan(str(tmp_path), "**/*.txt", 1)["next_cursor"]
    (sub / "z.txt").write_text("new")
    following = glob_scan.scan(str(tmp_path), "**/*.txt", 10, cursor)
    assert any(p.endswith("z.txt") for p in following["filenames"])
    with pytest.raises(ValueError):
        glob_scan.scan(str(tmp_path), "**/*.py", 2, cursor)


def test_cursor_rejects_escape(tmp_path):
    query = hashlib.sha256(json.dumps([str(tmp_path), "**/*"]).encode()).hexdigest()
    forged = {"query": query, "after": ["..", "secret"], "count": 1}
    with pytest.raises(ValueError):
        cursor = base64.urlsafe_b64encode(json.dumps(forged).encode()).decode()
        glob_scan.scan(str(tmp_path), "**/*", 2, cursor)

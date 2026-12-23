"""Ticket #08: local write-back snapshots + rollback. Temp HUGAGENT_HOME."""

from __future__ import annotations

import importlib


def _svc(tmp_path, monkeypatch):
    monkeypatch.setenv("HUGAGENT_HOME", str(tmp_path / "home"))
    import features.desktop.local.snapshots as s

    return importlib.reload(s)


def test_snapshot_then_rollback_restores_previous(tmp_path, monkeypatch):
    svc = _svc(tmp_path, monkeypatch)
    f = tmp_path / "doc.txt"
    assert svc.snapshot(str(f)) is None  # nothing to protect yet
    f.write_text("v1")
    assert svc.rollback(str(f)) is False
    # snapshot v1, then the agent overwrites to v2
    assert svc.snapshot(str(f)) is not None
    f.write_text("v2")
    assert svc.rollback(str(f)) is True
    assert f.read_text() == "v1"
    listed = svc.list_snapshotted_files()
    assert any(item["path"].endswith("doc.txt") and item["count"] >= 1 for item in listed)


def test_snapshots_are_pruned(tmp_path, monkeypatch):
    svc = _svc(tmp_path, monkeypatch)
    f = tmp_path / "b.txt"
    for i in range(15):
        f.write_text(f"v{i}")
        svc.snapshot(str(f))
    assert len(svc.list_snapshots(str(f))) <= 10  # _MAX_PER_FILE

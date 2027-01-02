"""OS link failures are reported without deleting source bytes or copying views."""

import errno
from pathlib import Path
import pytest
from core.foundation.infra.host_os import directory_links as junction
from features.desktop.capabilities import view


def locked(path):
    error = PermissionError(errno.EACCES, "resource is in use", str(path))
    error.winerror = 32
    return error


@pytest.fixture
def existing_view(tmp_path):
    source = tmp_path / "store"
    v1, v2 = source / "v1", source / "v2"
    for folder, body in ((v1, "version-one"), (v2, "version-two")):
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(body)
    directory = tmp_path / "view"
    link = directory / "report"
    junction.create_directory_link(link, v1, allowed_roots=[source])
    return source, v1, v2, directory, link


def deny_unlink(monkeypatch, link):
    original = junction.os.unlink

    def unlink(path, *args, **kwargs):
        if Path(path) == link:
            raise locked(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(junction.os, "unlink", unlink)


@pytest.mark.parametrize("replacement", [False, True], ids=["stale_link_cleanup", "replace_link"])
def test_view_reports_busy_link_and_retry_succeeds_after_unlock(
    existing_view, monkeypatch, replacement
):
    source, v1, v2, directory, link = existing_view
    with monkeypatch.context() as patch:
        deny_unlink(patch, link)
        report = view.build_view(
            directory, {"report": v2} if replacement else {}, allowed_roots=[source]
        )
        assert "report" in report.blocked
        assert "resource is in use" in report.blocked["report"]
        assert not report.changed
        assert junction.read_directory_link(link) == v1
        assert (link / "SKILL.md").read_text() == "version-one"
    report = view.build_view(
        directory, {"report": v2} if replacement else {}, allowed_roots=[source]
    )
    assert not report.blocked
    assert report.relinked == ["report"] if replacement else report.removed == ["report"]
    assert (v1 / "SKILL.md").read_text() == "version-one"
    assert (v2 / "SKILL.md").read_text() == "version-two"


def test_windows_case_collisions_block_before_mutation(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from features.desktop.capabilities import view

    monkeypatch.setattr(view, "os", SimpleNamespace(name="nt"))
    destination = tmp_path / "view"
    report = view.build_view(
        destination, {"Foo": tmp_path / "one", "foo": tmp_path / "two"}, allowed_roots=[tmp_path]
    )
    assert set(report.blocked) == {"Foo", "foo"}
    assert not destination.exists()

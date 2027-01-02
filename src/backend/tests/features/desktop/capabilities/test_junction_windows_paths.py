"""Windows path spelling checks; real junction behavior is exercised on Windows."""

import os
import pytest
from core.foundation.infra.host_os import directory_links as junction
from core.foundation.infra.host_os.directory_links import extended_windows_path as _extended_windows_path, strip_windows_prefix as _strip_windows_prefix


@pytest.mark.parametrize("raw, native", [
    (r"C:\Users\Aaron\long directory\data", "\\\\?\\" + r"C:\Users\Aaron\long directory\data"),
    (r"\\server\share\long directory", r"\\?\UNC\server\share\long directory"),
    (r"\\?\C:\directory\file", r"\\?\C:\directory\file"),
])
def test_extended_prefix_keeps_the_path_and_roundtrips(raw, native):
    assert _extended_windows_path(raw) == native
    assert _extended_windows_path(_strip_windows_prefix(native)) == native


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows junctions")
def test_long_target_is_readable_without_long_paths_policy(tmp_path):
    root = tmp_path / "allowed"
    target = root / ("a" * 100) / ("b" * 100) / ("c" * 100)
    native = junction.native_path(target)
    native.mkdir(parents=True)
    (native / "sentinel.txt").write_text("preserved")
    link = tmp_path / "view"
    junction.create_directory_link(link, target, allowed_roots=[root])
    assert (link / "sentinel.txt").read_text() == "preserved"
    assert junction.ensure_directory_link(link, target, allowed_roots=[root]) is False
    junction.remove_directory_link(link)
    assert (native / "sentinel.txt").read_text() == "preserved"


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows junctions")
def test_long_link_can_be_replaced_and_removed(tmp_path):
    root = tmp_path / "allowed"
    first, second = root / "first", root / "second"
    first.mkdir(parents=True)
    second.mkdir()
    (second / "sentinel.txt").write_text("preserved")
    link = tmp_path / ("x" * 100) / ("y" * 100) / ("z" * 100) / "view"
    junction.create_directory_link(link, first, allowed_roots=[root])
    assert junction.ensure_directory_link(link, second, allowed_roots=[root])
    assert junction.native_path(link / "sentinel.txt").read_text() == "preserved"
    junction.remove_directory_link(link)
    assert not junction.is_directory_link(link)
    assert (second / "sentinel.txt").read_text() == "preserved"


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows path semantics")
def test_extended_prefix_cannot_bypass_allowed_root(tmp_path):
    root, outside = tmp_path / "allowed", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    with pytest.raises(junction.LinkTargetOutsideRoot):
        junction.create_directory_link(
            tmp_path / "bad", junction.native_path(outside), allowed_roots=[root]
        )

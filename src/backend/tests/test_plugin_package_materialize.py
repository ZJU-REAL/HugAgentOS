"""Unpacking a retained plugin package: verified once, then served from the cache."""

import pytest
from core.capabilities.plugins.packaging import runtime_assets
from core.foundation.db.models.plugin_resource import PluginResourcePackage
from sqlalchemy import event


@pytest.fixture()
def package(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("PLUGIN_ASSET_CACHE_DIR", str(tmp_path / "cache"))
    source = tmp_path / "source"
    source.mkdir()
    (source / "plugin.json").write_text("{}")
    revision = runtime_assets.retain(db_session, source)
    db_session.commit()
    return revision


def test_an_unpacked_package_is_served_without_reading_its_archive(db_session, package):
    first = runtime_assets.materialize(db_session, package)
    db_session.expire_all()
    statements = []
    event.listen(
        db_session.get_bind(), "before_cursor_execute", lambda *args: statements.append(args[2])
    )
    assert runtime_assets.materialize(db_session, package) == first
    assert (first / "plugin.json").read_text() == "{}"
    assert len(statements) == 1 and "archive" not in statements[0]


def test_a_removed_package_is_unavailable_even_while_cached(db_session, package):
    runtime_assets.materialize(db_session, package)
    db_session.delete(db_session.get(PluginResourcePackage, package))
    db_session.commit()
    with pytest.raises(ValueError, match="package_assets_unavailable"):
        runtime_assets.materialize(db_session, package)


@pytest.mark.parametrize("revision", ["0" * 64, "../outside"])
def test_an_archive_that_does_not_match_its_revision_is_not_unpacked(db_session, package, revision):
    db_session.add(PluginResourcePackage(revision=revision, archive=b"other"))
    db_session.commit()
    with pytest.raises(ValueError, match="package_assets_unavailable"):
        runtime_assets.materialize(db_session, revision)


def test_losing_the_race_to_unpack_uses_the_winners_copy(db_session, package, monkeypatch):
    unpack = runtime_assets.zipfile.ZipFile.extract

    def overtaken(archive, item, root):
        winner = runtime_assets._cache_dir() / package
        winner.mkdir(exist_ok=True)
        (winner / "plugin.json").write_text("{}")
        return unpack(archive, item, root)

    monkeypatch.setattr(runtime_assets.zipfile.ZipFile, "extract", overtaken)
    target = runtime_assets.materialize(db_session, package)
    assert target.name == package and (target / "plugin.json").is_file()

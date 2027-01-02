"""A listing resolves its installations together, with the outcome of the exact resolver."""

import pytest
from core.foundation.db.models import InstalledPlugin
from core.foundation.db.models.plugin_resource import PluginResourcePackage
from fastapi import HTTPException
from features.workbench import installation_binding
from features.workbench.ui.workspace_enabled import set_enabled
from sqlalchemy import event
from sqlalchemy.orm.attributes import flag_modified
from tests.features.workbench.test_workbench_catalog_cost import client, package  # noqa: F401
from tests.features.workbench.workbench_plugin_support import import_package

USER = "wbcost"


def _outcome(call):
    try:
        found = call()
    except HTTPException as error:
        return error.status_code, error.detail
    if isinstance(found, HTTPException):
        return found.status_code, found.detail
    return found.install_id, found.revision, found.slug, found.ui


def _rows(db):
    return db.query(InstalledPlugin).order_by(InstalledPlugin.slug).all()


def _assert_same(db):
    rows = _rows(db)
    listed = installation_binding.listed(db, USER, rows)
    outcomes = {row.slug: _outcome(lambda: listed[row.install_id]) for row in rows}
    assert outcomes == {
        row.slug: _outcome(lambda: installation_binding.exact(db, row.slug, USER, row.install_id))
        for row in rows
    }
    return outcomes


def test_listing_matches_the_exact_resolver(client, db_session, monkeypatch):
    on, off, components = _rows(db_session)
    set_enabled(db_session, on, True, USER)
    set_enabled(db_session, off, False, USER)
    components.component_ids = {"skills": [{"id": "s1"}], "mcp": []}
    flag_modified(components, "component_ids")
    db_session.commit()
    from core.capabilities.catalog import resolver

    monkeypatch.setattr(resolver, "resolve_all_runtime_enabled", lambda db, user: (["s1"], [], []))
    outcomes = _assert_same(db_session)
    assert outcomes[off.slug] == (403, "plugin_not_enabled")
    assert (
        outcomes[on.slug][0] == on.install_id
        and outcomes[components.slug][0] == components.install_id
    )

    monkeypatch.setattr(
        resolver, "resolve_all_runtime_enabled", lambda db, user: ([], [], ["other"])
    )
    assert _assert_same(db_session)[components.slug] == (403, "plugin_not_enabled")

    # Without a stored package the plugin's own source directory decides.
    for row in (on, off, components):
        row.import_report = {}
        flag_modified(row, "import_report")
    db_session.commit()
    assert _assert_same(db_session)[on.slug] == (409, "plugin_package_missing")


def test_a_missing_package_is_reported_like_the_exact_resolver_does(client, db_session):
    rows = _rows(db_session)
    db_session.query(PluginResourcePackage).filter(
        PluginResourcePackage.revision == rows[0].import_report["package_revision"]
    ).delete()
    db_session.commit()
    with pytest.raises(ValueError, match="package_assets_unavailable"):
        installation_binding.listed(db_session, USER, _rows(db_session))


def test_listing_queries_do_not_grow_with_plugins_nor_read_archives(client, db_session):
    from features.workbench import catalog

    def statements():
        db_session.expunge_all()
        seen = []

        def record(_conn, _cursor, statement, *_rest):
            seen.append(statement)

        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", record)
        try:
            catalog.directory(db_session, USER)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert not any("plugin_resource_packages.archive" in statement for statement in seen)
        return len(seen)

    catalog.directory(db_session, USER)  # the first listing creates the service identity
    few = statements()
    for index in range(3, 7):
        import_package(client, package(index))
    assert statements() == few

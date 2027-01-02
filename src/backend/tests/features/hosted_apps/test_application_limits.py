"""Waits, downloads and text of hosted applications stay within what the database can take."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from features.hosted_apps import export, industry
from features.hosted_apps.relational import validated_row
from features.hosted_apps.schema import ColumnDefinition, RecordBatch, TableDefinition
from tests.features.hosted_apps.application_hosting_support import hosted  # noqa: F401
from tests.features.hosted_apps.test_application_hosting import create, data, table

HALF = "\ud83d"


@pytest.mark.parametrize("field, value", [
    ("note", "a\x00b"), ("note", HALF), ("meta", {"a": [HALF]}), ("meta", {HALF: 1}),
])
def test_text_the_database_cannot_take_is_refused(field, value):
    definition = TableDefinition(
        name="entries", columns=[ColumnDefinition(name="note"), ColumnDefinition(name="meta", type="json")]
    )
    with pytest.raises(HTTPException) as error:
        validated_row(definition, {field: value})
    assert error.value.status_code == 422
    fine = {"note": "好😀 \\u0000", "meta": {"a": "b\x00", "好": "😀"}}
    assert validated_row(definition, fine) == fine


def test_request_key_with_nul_is_refused():
    with pytest.raises(ValueError):
        RecordBatch(rows=[{"a": 1}], request_key="a\x00")


def test_bad_text_answers_422_over_http(hosted):  # noqa: F811
    client, _ = hosted
    app_id = create(client)
    table(client, app_id)
    path = f"/v1/applications/{app_id}/tables/entries/records"
    assert client.post(path, json={"rows": [{"name": "a\x00", "email": "a@example.test"}]}).status_code == 422
    assert client.get(path, params={"filters": '{"name": "a\\u0000"}'}).status_code == 422


def test_exports_are_limited_and_give_their_slot_back(hosted, monkeypatch):  # noqa: F811
    import threading

    client, _ = hosted
    app_id = create(client)
    table(client, app_id)
    data(client.post(f"/v1/applications/{app_id}/tables/entries/records",
                     json={"rows": [{"name": "A", "email": "a@example.test"}]}))
    monkeypatch.setattr(export, "_slots", threading.BoundedSemaphore(1))
    path = f"/v1/applications/{app_id}/tables/entries/export"
    assert client.get(path).status_code == client.get(path).status_code == 200
    from features.hosted_apps.data import ApplicationDataService

    def begin():
        return export.export_csv(ApplicationDataService(), app_id, "owner", "entries")

    running = begin()
    next(running)
    assert client.get(path).status_code == 503
    running.close()
    unread = begin()  # the client went away before the first chunk
    del unread
    assert "a@example.test" in client.get(path).text


def test_postgres_pool_has_bounded_waits(monkeypatch):
    from features.hosted_apps import store

    seen = {}

    class Connection:
        def __enter__(self):
            return SimpleNamespace(scalar=lambda *a: False)

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(store, "create_engine", lambda url, **kw: seen.update(kw) or SimpleNamespace(connect=Connection))
    monkeypatch.setattr("features.hosted_apps.config.application_hosting_settings",
                        SimpleNamespace(database_url="postgresql://u@h/apps"))
    store.application_engine.__wrapped__()
    from core.foundation.config.settings import settings
    from core.foundation.db.engine import thread_budget

    assert seen["pool_timeout"] == settings.db.pool_timeout
    assert f"lock_timeout={settings.db.pool_timeout * 1000}" in seen["connect_args"]["options"]
    assert seen["pool_size"] + seen["max_overflow"] == thread_budget().pool_size + thread_budget().overflow


def test_industry_import_waits_without_a_transaction_and_checks_duplicates_at_once(hosted, monkeypatch):  # noqa: F811
    from sqlalchemy import event

    from core.foundation.config.settings import settings
    from features.hosted_apps.data import ApplicationDataService

    client, engine = hosted
    app_id = create(client)
    source = [{"企业id": str(i), "企业名称": f"Company {i}"} for i in range(4)]
    monkeypatch.setattr(industry, "settings", settings, raising=False)
    monkeypatch.setattr("core.foundation.config.settings.settings", SimpleNamespace(edition=SimpleNamespace(edition="ee")))
    monkeypatch.setattr("core.capabilities.plugins.management.queries.list_installed",
                        lambda db, *a, **k: db.connection() and [{"slug": "industry-knowledge-center", "callable": True}])
    batches, waiting = iter([source[:3], source]), []

    with client.app.state.sessions() as db:
        def fetch(keyword, limit):
            waiting.append(db.in_transaction())
            return next(batches)

        monkeypatch.setattr(industry, "fetch_enterprises", fetch)
        service = ApplicationDataService()
        first = industry.import_enterprises(service, db, app_id, "owner", {"keyword": "x"})
        assert first["count"] == 3
        statements = []
        event.listen(engine, "before_cursor_execute", lambda c, cur, sql, *a: statements.append(sql))
        assert industry.import_enterprises(service, db, app_id, "owner", {"keyword": "x"})["count"] == 1
    assert waiting == [False, False]
    assert sum("company_id" in sql and sql.lstrip().startswith("SELECT") for sql in statements) == 1

"""Per-request work of the application data service."""

import pytest
from fastapi import HTTPException
from features.hosted_apps import store
from features.hosted_apps.data import ApplicationDataService
from features.hosted_apps.schema import (
    ApplicationDefinition,
    ColumnDefinition,
    RecordBatch,
    TableDefinition,
)
from sqlalchemy import create_engine, event, text

OWNER = "owner"


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'applications.sqlite'}")
    yield engine
    engine.dispose()


@pytest.fixture
def statements(engine):
    seen = []
    event.listen(engine, "before_cursor_execute", lambda _c, _cur, sql, *_rest: seen.append(sql))
    return seen


def test_provisioning_is_asked_until_it_is_there(engine, statements):
    for _ in range(2):
        with pytest.raises(HTTPException) as error:
            store.require_store(engine)
        assert error.value.status_code == 503
    store.initialize_store(engine)
    store.require_store(engine)
    statements.clear()
    ApplicationDataService(engine)
    assert statements == []


def test_a_batch_is_inserted_together_and_keeps_omitted_columns_null(engine, statements):
    store.initialize_store(engine)
    service = ApplicationDataService(engine)
    app = service.create(OWNER, ApplicationDefinition(title="App"))
    service.define_table(
        app["id"],
        OWNER,
        TableDefinition(
            name="items",
            columns=[ColumnDefinition(name="label"), ColumnDefinition(name="extra", type="json")],
        ),
    )
    statements.clear()
    rows = [{"label": "a"}, {"label": "b"}, {"label": "c", "extra": {"k": 1}}, {"label": "d"}]
    saved = service.insert(app["id"], OWNER, "items", RecordBatch(rows=rows))["items"]
    assert [row["label"] for row in saved] == ["a", "b", "c", "d"]
    assert sum(sql.startswith(f"INSERT INTO app_{app['id']}_items") for sql in statements) == 3
    with engine.connect() as connection:
        stored = connection.execute(
            text(f"SELECT label, extra IS NULL FROM app_{app['id']}_items ORDER BY label")
        )
        assert [tuple(row) for row in stored] == [("a", 1), ("b", 1), ("c", 0), ("d", 1)]

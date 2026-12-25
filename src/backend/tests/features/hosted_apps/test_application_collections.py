"""Public collection migration behavior and structured survey columns."""

import pytest
from features.hosted_apps.data import ApplicationDataService
from features.hosted_apps.schema import ApplicationDefinition, RecordBatch, TableDefinition
from fastapi import HTTPException
from tests.features.hosted_apps.test_application_hosting import hosted


def survey(engine, **definition):
    """A new application of ``owner`` with one table."""
    service = ApplicationDataService(engine)
    app = service.create("owner", ApplicationDefinition(title="Collection"))
    service.define_table(app["id"], "owner", TableDefinition(**definition))
    return service, app


def test_public_collection_compare_and_swap(hosted):
    _, engine = hosted
    service, app = survey(
        engine, name="tasks", public_read=True, public_replace=True,
        columns=[{"name": "task_id", "unique": True, "required": True}, {"name": "title"}],
    )
    from features.hosted_apps.collections import read_collection, replace_collection

    original = read_collection(service, app["id"], "owner", "tasks")
    updated = replace_collection(
        service, app["id"], "owner", "tasks", original["revision"],
        [{"task_id": "two"}, {"task_id": "one", "title": "First"}],
    )
    # An omitted optional field stays empty and does not erase the others.
    assert {row["task_id"]: row["title"] for row in updated["items"]} == {"one": "First", "two": None}
    with pytest.raises(HTTPException) as error:
        replace_collection(service, app["id"], "owner", "tasks", original["revision"], [])
    assert error.value.status_code == 409
    assert read_collection(service, app["id"], "owner", "tasks") == updated
    emptied = replace_collection(service, app["id"], "owner", "tasks", updated["revision"], [])
    assert emptied["items"] == []


def test_json_survey_and_private_read(hosted):
    _, engine = hosted
    service, app = survey(
        engine, name="responses", public_insert=True, columns=[{"name": "ratings", "type": "json"}],
    )
    service.insert(app["id"], "owner", "responses", RecordBatch(rows=[{"ratings": {"a": 4}}]))
    assert service.query(app["id"], "owner", "responses")["items"][0]["ratings"] == {"a": 4}
    from features.hosted_apps.collections import read_collection

    with pytest.raises(HTTPException) as error:
        read_collection(service, app["id"], "owner", "responses")
    assert error.value.status_code == 404


@pytest.mark.parametrize("rows", [[None], [1], [["title"]], [{"title": float("nan")}]])
def test_collection_rejects_invalid_rows(hosted, rows):
    _, engine = hosted
    from features.hosted_apps.collections import replace_collection

    with pytest.raises(HTTPException) as error:
        replace_collection(
            ApplicationDataService(engine), "a" * 32, "owner", "tasks", "a" * 64, rows
        )
    assert error.value.status_code == 422


def test_json_constraints_and_mcp_filters(hosted):
    from features.hosted_apps.deployments import ApplicationDeploymentService
    from features.hosted_apps.schema import ColumnDefinition, ToolDefinition
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ColumnDefinition(name="ratings", type="json", unique=True)
    _, engine = hosted
    service, app = survey(engine, name="responses", columns=[{"name": "ratings", "type": "json"}])
    tool = ToolDefinition(
        name="query", description="Query", table="responses",
        fields=["ratings"], filters=["ratings"],
    )
    with pytest.raises(HTTPException) as error:
        ApplicationDeploymentService(engine).publish_mcp(app["id"], "owner", [tool])
    assert error.value.status_code == 422
    with pytest.raises(HTTPException) as query_error:
        service.query(app["id"], "owner", "responses", filters={"ratings": {"value": 1}})
    assert query_error.value.status_code == 422


def test_public_data_route_precedes_static_site_catch_all():
    from api.app import app

    paths = [route.path for route in app.routes if hasattr(route, "path")]
    assert paths.index("/site/{slug}/__api/data/{table}") < paths.index(
        "/site/{slug}/{path:path}"
    )

"""The task list can carry each task's latest run, filter by project, and page past 50."""
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.auth.backend import UserContext, get_current_user
from core.db.engine import get_db
from core.infra.time import utc_now
from features.automation.api.automations import router
from features.automation.models import ScheduledTask, ScheduledTaskRun
from features.automation.service import AutomationService
from features.automation.constants import SUMMARY_LIMIT_BRIEF


def _task(db, user_id="u1", project_id=None, minutes_ago=0):
    task = AutomationService(db).create_task(
        user_id=user_id, task_type="prompt", prompt="run", cron_expression="30 10 29 6 *",
    )
    task.created_at = utc_now() - timedelta(minutes=minutes_ago)
    if project_id:
        task.extra_data = {**(task.extra_data or {}), "project_id": project_id}
    db.commit()
    return task


def _run(db, task, minutes_ago, *, status="success", chat_id=None, summary="ok"):
    run = ScheduledTaskRun(
        run_id=f"r_{task.task_id[-6:]}_{minutes_ago}", task_id=task.task_id, status=status,
        chat_id=chat_id, result_summary=summary, started_at=utc_now() - timedelta(minutes=minutes_ago),
    )
    db.add(run)
    db.commit()
    return run


@pytest.fixture
def client(db_session):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: UserContext(
        user_id="u1", user_center_id="u1", username="u1"
    )
    return TestClient(app)


def test_list_without_include_keeps_old_shape(client, db_session):
    _run(db_session, _task(db_session), 1)
    item = client.get("/v1/automations").json()["data"][0]
    assert "latest_run" not in item and "latest_chat_run" not in item


def test_include_latest_run_returns_newest_and_newest_with_chat(client, db_session):
    task = _task(db_session)
    idle = _task(db_session, minutes_ago=5)
    _run(db_session, task, 30, chat_id="chat-old")
    _run(db_session, task, 20, chat_id="chat-new", summary="x" * (SUMMARY_LIMIT_BRIEF + 50))
    _run(db_session, task, 1, status="running")
    _task(db_session, user_id="someone-else")
    items = {i["task_id"]: i for i in client.get("/v1/automations?include=latest_run").json()["data"]}
    assert set(items) == {task.task_id, idle.task_id}
    assert items[task.task_id]["latest_run"]["status"] == "running"
    assert "usage" not in items[task.task_id]["latest_run"]
    chat_run = items[task.task_id]["latest_chat_run"]
    assert chat_run["chat_id"] == "chat-new"
    assert len(chat_run["result_summary"]) == SUMMARY_LIMIT_BRIEF + 1  # truncated with an ellipsis
    assert items[idle.task_id]["latest_run"] is None and items[idle.task_id]["latest_chat_run"] is None


def test_latest_chat_run_is_omitted_when_latest_run_has_a_chat(client, db_session):
    task = _task(db_session)
    _run(db_session, task, 30, chat_id="chat-old")
    _run(db_session, task, 1, chat_id="chat-new")
    item = client.get("/v1/automations?include=latest_run").json()["data"][0]
    assert item["latest_run"]["chat_id"] == "chat-new"
    assert item["latest_chat_run"] is None


def test_project_filter_and_paging_reach_old_tasks(client, db_session):
    for index in range(60):
        _task(db_session, minutes_ago=index)
    old_project = [_task(db_session, project_id="p1", minutes_ago=100 + index) for index in range(3)]
    assert len(client.get("/v1/automations").json()["data"]) == 50
    page = client.get("/v1/automations?limit=200").json()["data"]
    assert len(page) == 63
    second = client.get("/v1/automations?limit=50&offset=50").json()["data"]
    assert [i["task_id"] for i in second] == [i["task_id"] for i in page[50:]]
    in_project = client.get("/v1/automations?project_id=p1").json()["data"]
    assert [i["task_id"] for i in in_project] == [t.task_id for t in old_project]
    assert client.get("/v1/automations?limit=501").status_code == 422
    assert client.get("/v1/automations?include=everything").status_code == 422


def test_recent_runs_caps_each_task_and_is_owner_only(client, db_session):
    busy = _task(db_session)
    quiet = _task(db_session, minutes_ago=1)
    for minute in range(15):
        _run(db_session, busy, minute)
    _run(db_session, quiet, 100)
    _run(db_session, _task(db_session, user_id="someone-else"), 0)
    runs = client.get("/v1/automations/recent-runs?per_task=10").json()["data"]
    assert [r["task_id"] for r in runs].count(busy.task_id) == 10
    assert runs[-1]["task_id"] == quiet.task_id
    assert [r["started_at"] for r in runs] == sorted((r["started_at"] for r in runs), reverse=True)
    assert len(client.get("/v1/automations/recent-runs?limit=3").json()["data"]) == 3


def test_recent_runs_route_does_not_shadow_task_detail(client, db_session):
    task = _task(db_session)
    assert client.get(f"/v1/automations/{task.task_id}").json()["data"]["task_id"] == task.task_id
    assert db_session.query(ScheduledTask).count() == 1

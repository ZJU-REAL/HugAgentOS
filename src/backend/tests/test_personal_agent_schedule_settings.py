"""Schedule settings through the authenticated API and scheduling boundary."""
import pytest
from personal_agent.api.agent import router; from personal_agent.api.dependencies import service
from personal_agent.context import AgentContext
from personal_agent.identity import config as identity_config
from personal_agent.models import PersonalAgent
from personal_agent.scheduling import heartbeat, schedules
from tests.test_personal_agent_routing import sessions, personal_agent_on  # noqa: F401
from tests.http_support import make_api_client


@pytest.fixture
def svc(sessions):
    """The services of an owner who has an agent, on one open session."""
    with sessions() as db:
        svc = AgentContext(db, "owner")
        svc.identity.ensure()
        yield svc


@pytest.fixture
def db(svc):
    return svc.db


@pytest.fixture
def no_checks(monkeypatch):
    """Schedules alone: agents are not scheduled for proactive checks. Ask for it before `svc` and `db`."""
    monkeypatch.setattr(heartbeat, "seed_if_new", lambda *args, **kwargs: False)


def client_for(db, uid):
    return make_api_client(router, overrides={service: lambda: AgentContext(db, uid)})


def test_owner_edits_schedule_in_place_and_new_instruction_fires(svc, db):
    item = schedules.create(db, "owner", "Mail", "Read mail", cron="0 8 * * *", timezone="UTC")
    with client_for(db, "owner") as client:
        response = client.patch("/v1/personal-agent/schedules/" + item["id"], json={
            "title": "Report", "instruction": "Summarize mail", "cron": "0 9 * * *", "timezone": "Asia/Shanghai"})
    assert response.status_code == 200
    updated = response.json()["data"]
    assert updated["id"] == item["id"] and updated["title"] == "Report"
    assert updated["next_run"].endswith("09:00:00+08:00")
    assert len(schedules.listing(svc.identity.agent().config)) == 1
    assert schedules.fire_due(db, now=4102444800) == 1
    assert svc.tasks.list()[0]["goal"] == "【定时任务：Report，现在执行】Summarize mail"


def test_schedule_edits_are_owner_scoped_and_reject_stale_settings(db):
    AgentContext(db, "other").identity.ensure()
    item = schedules.create(db, "owner", "Mail", "Read mail", cron="0 8 * * *", timezone="UTC")
    url = "/v1/personal-agent/schedules/" + item["id"]
    with client_for(db, "other") as client:
        assert client.patch(url, json={"title": "Other"}).status_code == 404
    with client_for(db, "owner") as client:
        assert client.patch(url, json={"title": "New", "revision": 0}).status_code == 200
        assert client.patch(url, json={"title": "Stale", "revision": 0}).status_code == 409
    [current] = schedules.listing(AgentContext(db, "owner").identity.agent().config)
    assert current["title"] == "New" and current["next_run"] == item["next_run"]


@pytest.mark.parametrize("patch", [{"cron": "* * * * *"}, {"timezone": "Unknown/Zone"}, {"run_at": "2000-01-01T00:00"}, {"title": "   "}, {"instruction": None}, {"cron": "0 8 * * *", "run_at": "2099-01-01T08:00"}])
def test_invalid_schedule_update_preserves_saved_settings(svc, db, patch):
    item = schedules.create(db, "owner", "Mail", "Read mail", cron="0 8 * * *", timezone="UTC")
    with client_for(db, "owner") as client:
        assert client.patch("/v1/personal-agent/schedules/" + item["id"], json=patch).status_code in (409, 422)
    assert schedules.listing(svc.identity.agent().config) == [item]


def test_paused_schedule_does_not_fire_and_can_be_changed_to_once(svc, db):
    item = schedules.create(db, "owner", "Mail", "Read mail", cron="0 8 * * *", timezone="UTC")
    paused = schedules.update_schedule(db, "owner", item["id"], {"enabled": False})
    assert paused["next_run"] is None
    assert schedules.fire_due(db, now=4102444800) == 0
    assert svc.tasks.list() == []
    once = schedules.update_schedule(db, "owner", item["id"], {"enabled": True, "run_at": "2099-01-01T08:00", "timezone": "Asia/Shanghai"})
    assert once["cron"] is None and once["next_run"] == "2099-01-01T08:00:00+08:00"
    assert schedules.fire_due(db, now=4070908801) == 1
    assert schedules.fire_due(db, now=4070908801) == 0
    assert schedules.listing(svc.identity.agent().config) == []


def test_scheduler_reloads_settings_after_scanning_due_owners(svc, db, monkeypatch):
    item = schedules.create(db, "owner", "Mail", "Old instructions", run_at="2099-01-01T08:00", timezone="UTC")
    original = identity_config.locked_agent
    def edit_before_lock(session, uid):
        # The owner pauses the schedule after the scheduler found the agent due and before it locks the row.
        monkeypatch.setattr(identity_config, "locked_agent", original)
        schedules.update_schedule(session, uid, item["id"], {"enabled": False})
        return original(session, uid)
    monkeypatch.setattr(identity_config, "locked_agent", edit_before_lock)
    assert schedules.fire_due(db, now=4102444800) == 0
    assert svc.tasks.list() == []


def column(db, uid="owner"):
    from sqlalchemy import select
    db.expire_all()
    return db.scalar(select(PersonalAgent.next_due_at).where(PersonalAgent.user_id == uid))


def test_next_due_at_follows_every_change_of_a_schedule(no_checks, svc, db):
    assert column(db) is None
    daily = schedules.create(db, "owner", "Mail", "Read mail", cron="0 8 * * *", timezone="UTC")
    first = column(db)
    assert first is not None and first == svc.identity.agent().config["schedules"][0]["next_run"]
    once = schedules.create(db, "owner", "Call", "Call Bob", run_at="2099-01-01T08:00", timezone="UTC")
    assert column(db) == first
    schedules.update_schedule(db, "owner", daily["id"], {"enabled": False})
    assert column(db) == 4070937600.0                                    # only the one-time task is left
    schedules.update_schedule(db, "owner", daily["id"], {"enabled": True, "cron": "0 9 * * *"})
    assert column(db) == first + 3600
    schedules.delete(db, "owner", daily["id"])
    assert column(db) == 4070937600.0
    # Fired: a one-time task is spent, and nothing is due any more.
    assert schedules.fire_due(db, now=4070937601) == 1 and column(db) is None
    assert schedules.fire_due(db, now=4102444800) == 0
    assert once["id"] and schedules.listing(svc.identity.agent().config) == []


def test_the_scheduler_reads_only_the_agents_the_column_names(no_checks, db, monkeypatch):
    AgentContext(db, "other").identity.ensure()
    schedules.create(db, "owner", "Mail", "Read mail", cron="0 8 * * *", timezone="UTC")
    looked = []
    fire = schedules.fire_schedules
    monkeypatch.setattr(schedules, "fire_schedules", lambda db, uid, now: looked.append(uid) or fire(db, uid, now))
    # Nothing is due before the time; at the time only the owner with a due schedule is read.
    assert schedules.fire_due(db, now=column(db) - 1) == 0 and looked == []
    assert schedules.fire_due(db, now=4102444800) == 1 and looked == ["owner"]
    # A row without the column is not seen (a database that got the column without the migration's
    # backfill); the one pass at start gives it back.
    row = db.query(PersonalAgent).filter(PersonalAgent.user_id == "owner").one()
    row.next_due_at = None
    db.commit()
    assert schedules.fire_due(db, now=4102444800 + 2 * 86400) == 0
    assert schedules.backfill(db) == 1 and schedules.backfill(db) == 0
    assert schedules.fire_due(db, now=4102444800 + 2 * 86400) == 1


def test_any_write_of_the_config_keeps_the_column_with_it(no_checks, db):
    """End-to-end finding 13: a column later than the config is found by no sweep. So no write of the
    config can leave it behind, whether or not it goes through schedules.store."""
    schedules.create(db, "owner", "Mail", "Read mail", cron="0 8 * * *", timezone="UTC")
    right = column(db)
    # A writer that knows nothing of schedules moves a time (or writes back the config it read earlier).
    def earlier(config): config["schedules"] = [{**item, "next_run": right - 7200} for item in config["schedules"]]
    identity_config.update_config(db, "owner", earlier)
    assert column(db) == right - 7200
    row = db.query(PersonalAgent).filter(PersonalAgent.user_id == "owner").one()
    row.config = {**row.config, "schedules": [], "name": "x"}
    db.commit()
    assert column(db) is None
    assert PersonalAgent(config={"schedules": [{"next_run": 9.0}]}).next_due_at == 9.0


def test_an_agent_whose_scheduling_raises_is_not_tried_in_every_sweep(no_checks, db, monkeypatch):
    """Review C2: one broken agent is put off a few minutes; the others are served in the same sweep."""
    for uid in ("owner", "other"):
        AgentContext(db, uid).identity.ensure()
        schedules.create(db, uid, "Mail", "Read mail", cron="0 8 * * *", timezone="UTC")
    due = column(db)
    raised = []

    def broken(db, uid, now, hold=None):
        if uid != "owner": return False
        raised.append(now)
        raise RuntimeError("statement timeout")
    monkeypatch.setattr(heartbeat, "fire_one", broken)
    started = [schedules.sweep(db, due + 15 * n)[0] for n in range(40)]
    # Both schedules fired; the broken agent was looked at again only after ERROR_RETRY_SEC, twice in ten minutes.
    assert sum(started) == 2 and raised == [due, due + 300]
    assert column(db, "owner") == due + 300 + schedules.ERROR_RETRY_SEC


def test_schedule_instruction_is_hidden_and_its_result_names_the_schedule(svc, db):
    from personal_agent.conversation.attention import search
    svc.conversation.append(svc.identity.agent(), "user", "你好", None, "own:1")
    schedules.create(db, "owner", "早报", "整理今日资讯", cron="0 8 * * *", timezone="UTC")
    assert schedules.fire_due(db, now=4102444800) == 1
    task = svc.tasks.list()[0]
    assert task["goal"].endswith("整理今日资讯")
    rows = svc.conversation.list()
    assert [row["content"] for row in rows] == ["你好"]
    assert search(svc, "整理今日资讯")["messages"] == []
    svc.conversation.append(svc.identity.agent(), "assistant", "今日三条动态", task["id"])
    db.commit()
    rows = svc.conversation.list()
    assert [(row["content"], row["schedule_title"]) for row in rows] == [("你好", None), ("今日三条动态", "早报")]

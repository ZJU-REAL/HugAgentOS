"""Public session bridge contract: consent, isolation, receipts and replay."""

import time
import pytest
from core.foundation.db.models import UserShadow
from personal_agent.computer import devices
from personal_agent.computer.devices import heartbeat, pair
from personal_agent.context import AgentContext
from personal_agent.models import PersonalDevice, PersonalDeviceCommand, PersonalSessionOperation
from personal_agent.sessions import session_queue
from personal_agent.sessions.session_queue import submit, poll, acknowledge, consent, view
from tests.db_support import memory_engine, session_factory
from tests.personal_agent_db_support import patch_pa_db
from tests.test_personal_agent import start_run


@pytest.fixture
def db():
    engine = memory_engine()
    with session_factory(engine)() as session:
        session.add_all(
            [UserShadow(user_id=u, user_center_id=u, username=u) for u in ("owner", "other")]
        )
        session.commit()
        yield session
    engine.dispose()


class Laptop:
    """A paired computer of the owner, and its calls to the session queue."""

    def __init__(self, db, platform="macos", capabilities=("hugagent.sessions",), sessions=True):
        self.db = db
        device = pair(db, "owner", "Laptop", platform, list(capabilities))
        self.id, self.token, self.target = device["id"], device["token"], "device:" + device["id"]
        if sessions:
            self.consent(True)

    def consent(self, enabled):
        return consent(self.db, self.id, self.token, enabled)

    def submit(self, operation, args, key, *run, user="owner"):
        return submit(self.db, user, self.target, operation, args, key, *run)

    def poll(self):
        return poll(self.db, self.id, self.token)

    def acknowledge(self, ident, result):
        return acknowledge(self.db, self.id, self.token, ident, result)

    def heartbeat(self, control, sessions):
        return heartbeat(self.db, self.id, self.token, control, sessions)


def test_consent_is_separate_and_operations_are_not_replayed(db):
    device = Laptop(db, "windows", sessions=False)
    with pytest.raises(ValueError):
        device.submit("chat.create", {"title": "A"}, "key")
    device.consent(True)
    first = device.submit("chat.create", {"title": "A"}, "key")
    assert device.submit("chat.create", {"title": "A"}, "key")["id"] == first["id"]
    with pytest.raises(ValueError):
        device.submit("chat.create", {"title": "B"}, "key")
    command = device.poll()
    assert command["id"] == first["id"] and device.poll() is None
    with pytest.raises(LookupError):
        view(db, "other", first["id"])
    device.acknowledge(first["id"], {"chat_id": "local"})
    assert view(db, "owner", first["id"])["result"] == {"chat_id": "local"}
    assert device.acknowledge(first["id"], {"chat_id": "local"})["accepted"]
    with pytest.raises(ValueError):
        device.acknowledge(first["id"], {"chat_id": "changed"})


def test_revoke_and_deadline_fence_pending_work(db):
    device = Laptop(db, "linux")
    job = device.submit("chat.list", {}, "list")
    device.consent(False)
    assert view(db, "owner", job["id"])["status"] == "revoked"
    assert device.poll() is None
    device.consent(True)
    with pytest.raises(LookupError):
        device.submit("chat.list", {}, "other", user="other")
    with pytest.raises(ValueError):
        device.submit("shell.exec", {}, "bad")


def test_queued_task_operations_are_revoked_when_task_execution_changes(db):
    from personal_agent.sessions.session_queue import check

    device = Laptop(db, "linux")
    task = AgentContext(db, "owner").tasks.submit("Manage sessions", "task")["id"]
    row = start_run(db, task, lease=100)
    first = device.submit("chat.create", {"title": "A"}, "A", task, "run")
    row.run_id = "replacement-run"
    db.commit()
    assert device.poll() is None
    assert view(db, "owner", first["id"])["status"] == "revoked"
    row.run_id = "run"
    db.commit()
    second = device.submit("chat.create", {"title": "B"}, "B", task, "run")
    assert device.poll()["id"] == second["id"]
    row.run_id = "replacement-run"
    db.commit()
    with pytest.raises(LookupError):
        check(db, device.id, device.token, second["id"])


async def test_task_grants_are_bound_to_run_owner_and_running_lease(db, monkeypatch):
    from starlette.requests import Request
    from fastapi import HTTPException
    from core.foundation.infra.ephemeral import LocalEphemeralState
    from personal_agent.sessions import session_auth
    from personal_agent.tools import task_files, tools

    store = LocalEphemeralState()
    monkeypatch.setattr(session_auth, "get_ephemeral_state", lambda: store)
    patch_pa_db(monkeypatch, session_factory(db.bind), tools, task_files)
    task = AgentContext(db, "owner").tasks.submit("Read sessions", "grant")["id"]
    row = start_run(db, task, lease=100)
    token = await session_auth.mint(task, "owner", 30)
    request = Request(
        {"type": "http", "headers": [(b"authorization", ("Bearer " + token).encode())]}
    )
    user, grant = await session_auth.resolve(request)
    assert user.user_id == "owner" and grant["task"] == task
    for field, value in (("run_id", "replacement-run"), ("owner", "replacement"), ("lease_until", time.time() - 1)):
        valid = getattr(row, field)
        setattr(row, field, value)
        db.commit()
        with pytest.raises(HTTPException) as exc:
            await session_auth.resolve(request)
        assert exc.value.status_code == 401
        setattr(row, field, valid)
        db.commit()
    assert (await session_auth.resolve(request))[1]["task"] == task
    await store.drop(session_auth.key(token))
    with pytest.raises(HTTPException):
        await session_auth.resolve(request)


def test_project_operations_map_to_fixed_endpoints():
    from hugagent_cli.contract import READS, endpoint, validate

    assert {"project.list", "project.get", "project.chats"} <= READS
    assert endpoint("project.list", {"q": "Alpha", "page": 1}) == (
        "GET",
        "/v1/projects?q=Alpha&page=1",
        None,
    )
    assert endpoint("project.chats", {"project_id": "proj_1", "page_size": 5}) == (
        "GET",
        "/v1/projects/proj_1/chats?page_size=5",
        None,
    )
    assert endpoint("chat.create", {"title": "T", "project_id": "proj_1"}) == (
        "POST",
        "/v1/chats",
        {"title": "T", "project_id": "proj_1"},
    )
    assert endpoint("chat.send", {"chat_id": "c1", "message": "m"})[2] == {
        "chat_id": "c1",
        "message": "m",
        "stream": True,
    }
    # A chat keeps its own project; sending never re-targets it.
    for operation, bad in (
        ("project.get", {"project_id": "../x"}),
        ("project.get", {}),
        ("chat.send", {"chat_id": "c1", "message": "m", "project_id": "proj_1"}),
    ):
        with pytest.raises(ValueError):
            validate(operation, bad)


def test_send_runs_in_the_chats_own_project(db):
    from core.chat.admission.start import _check_project
    from core.chat.schemas import ChatRequest
    from core.foundation.db.models import ChatSession, Project

    db.add_all(
        [
            Project(project_id="proj_1", name="P", kind="personal", owner_user_id="owner"),
            Project(project_id="proj_2", name="Q", kind="personal", owner_user_id="owner"),
            ChatSession(chat_id="chat_a", user_id="owner", title="A", project_id="proj_1"),
        ]
    )
    db.commit()
    for sent in (None, "proj_2"):
        request = ChatRequest(chat_id="chat_a", message="hi", project_id=sent)
        _check_project(db, request, "owner")
        assert request.project_id == "proj_1"
    foreign = ChatRequest(chat_id="chat_a", message="hi")
    _check_project(db, foreign, "other")
    assert foreign.project_id is None


def test_transport_accepts_only_wellformed_and_permitted_servers(monkeypatch):
    from hugagent_cli.transport import Client

    for server in ("http://127.0.0.1:3001/api?host=remote", "https://user:pass@remote.example/api"):
        with pytest.raises(ValueError):
            Client(server, "secret")
    monkeypatch.delenv("HUGAGENT_ALLOW_HTTP", raising=False)
    assert Client("http://10.0.0.5/api", "secret").server == "http://10.0.0.5/api"
    monkeypatch.setenv("HUGAGENT_ALLOW_HTTP", "0")
    with pytest.raises(ValueError):
        Client("http://10.0.0.5/api", "secret")
    assert Client("https://10.0.0.5/api", "secret")
    assert Client("http://backend:3001", "secret")


def test_a_lost_read_is_handed_out_again_but_a_write_never_is(db, monkeypatch):
    device = Laptop(db)
    read = device.submit("chat.list", {}, "read")
    write = device.submit("chat.create", {"title": "A"}, "write")
    assert device.poll()["id"] == read["id"]
    assert device.poll()["id"] == write["id"]
    # Too soon: the device may still be running it.
    assert device.poll() is None
    later = time.time() + session_queue.REDELIVER_AFTER + 1
    monkeypatch.setattr(session_queue.time, "time", lambda: later)
    assert device.poll()["id"] == read["id"]
    assert device.poll() is None
    device.acknowledge(read["id"], {"items": []})
    assert view(db, "owner", read["id"])["status"] == "completed"


def test_heartbeat_keeps_the_device_online_and_applies_consent_once(db):
    device = Laptop(db, capabilities=("hugagent.sessions", "observe"), sessions=False)
    beat = device.heartbeat(True, True)
    assert beat["protocol"] == 2 and beat["control_enabled"] and beat["sessions_enabled"]
    assert abs(beat["server_time"] - time.time()) < 5
    row = db.get(PersonalDevice, device.id)
    epochs = (row.epoch, row.session_epoch)
    # Restating the same consent changes nothing but liveness.
    device.heartbeat(True, True)
    assert (row.epoch, row.session_epoch) == epochs
    job = device.submit("chat.list", {}, "hb")
    # Withdrawing revokes pending work under new epochs, once.
    device.heartbeat(False, False)
    assert (row.epoch, row.session_epoch) == (epochs[0] + 1, epochs[1] + 1)
    assert view(db, "owner", job["id"])["status"] == "revoked"
    device.heartbeat(False, False)
    assert (row.epoch, row.session_epoch) == (epochs[0] + 1, epochs[1] + 1)


def test_heartbeat_never_turns_on_sessions_the_device_was_not_paired_for(db):
    device = Laptop(db, capabilities=(), sessions=False)
    assert device.heartbeat(False, True)["sessions_enabled"] is False


def test_a_revoked_device_cannot_heartbeat(db):
    device = Laptop(db, capabilities=(), sessions=False)
    db.get(PersonalDevice, device.id).revoked = 1
    db.commit()
    with pytest.raises(LookupError):
        device.heartbeat(False, False)


def test_a_write_that_expired_unsent_can_be_asked_again(db, monkeypatch):
    device = Laptop(db)
    first = device.submit("chat.create", {"title": "A"}, "same")
    later = time.time() + 120
    monkeypatch.setattr(session_queue.time, "time", lambda: later)
    # The device must look online at the later time too.
    db.get(PersonalDevice, device.id).last_seen = later
    assert view(db, "owner", first["id"])["status"] == "expired"
    again = device.submit("chat.create", {"title": "A"}, "same")
    assert again["id"] != first["id"] and again["status"] == "queued"


def test_a_sent_write_is_never_queued_again(db, monkeypatch):
    device = Laptop(db)
    first = device.submit("chat.create", {"title": "A"}, "same")
    device.poll()
    later = time.time() + 120
    monkeypatch.setattr(session_queue.time, "time", lambda: later)
    again = device.submit("chat.create", {"title": "A"}, "same")
    assert again["id"] == first["id"] and again["status"] == "outcome_unknown"


def test_receipt_size_is_measured_as_utf8(db):
    device = Laptop(db)
    job = device.submit("chat.history", {"chat_id": "c1"}, "h")
    device.poll()
    # 1.5 MB of Chinese as UTF-8, 3 MB if escaped.
    text = "中" * 500_000
    assert device.acknowledge(job["id"], {"text": text})["accepted"]


def test_old_reads_are_pruned_but_writes_kept(db, monkeypatch):
    device = Laptop(db)
    read = device.submit("chat.list", {}, "r")
    write = device.submit("chat.create", {"title": "A"}, "w")
    later = time.time() + session_queue.KEEP_SECONDS + 120
    monkeypatch.setattr(session_queue.time, "time", lambda: later)
    session_queue.prune(db)
    db.expire_all()
    assert db.get(PersonalSessionOperation, read["id"]) is None
    assert db.get(PersonalSessionOperation, write["id"]) is not None


def test_a_command_no_device_took_is_withdrawn_as_not_executed(db):
    device = Laptop(db, capabilities=("observe",), sessions=False)
    for ident, status in (("q", "queued"), ("s", "sent")):
        db.add(PersonalDeviceCommand(id=ident, device_id=device.id, epoch=1, work_item_id="w",
                                     action={"type": "observe"}, status=status, deadline=time.time()))
    db.commit()
    assert devices._give_up(db, "q")["not_executed"]
    assert db.get(PersonalDeviceCommand, "q").status == "revoked"
    assert devices._give_up(db, "s")["outcome_unknown"]


def test_a_run_on_the_users_computer_is_asked_about_until_it_ends(db, monkeypatch):
    from personal_agent.sessions import session_watch
    monkeypatch.setattr(session_watch, "SessionLocal", session_factory(db.get_bind()))

    device = Laptop(db)
    send = PersonalSessionOperation(id="pa_session_send", user_id="owner", target=device.target,
        device_id=device.id, request_key="tool:send", operation="chat.send", args={}, work_item_id=None,
        status="completed", result={"run_id": "run_1"}, deadline=time.time())
    db.add(send)
    db.commit()
    # Offline: nothing is asked of a computer that cannot answer.
    db.get(PersonalDevice, device.id).last_seen = time.time() - 60
    db.commit()
    assert session_watch.device_run_ended(db, send, "run_1") is None
    assert db.query(PersonalSessionOperation).count() == 1
    device.consent(True)
    assert session_watch.device_run_ended(db, send, "run_1") is None
    db.expire_all()
    assert session_watch.device_run_ended(db, send, "run_1") is None  # one check at a time
    check = device.poll()
    assert check["operation"] == "run.status" and check["args"] == {"run_id": "run_1"}
    device.acknowledge(check["id"], {"status": "completed"})
    assert session_watch.device_run_ended(db, send, "run_1") == {"status": "completed"}
    text = session_watch.describe_device_run(send.target, {"status": "completed"})
    assert "finished" in text and "chat.history" in text


def test_old_commands_are_pruned_by_maintenance(db, monkeypatch):
    device = Laptop(db, capabilities=("observe",), sessions=False)
    db.add_all([PersonalDeviceCommand(id=ident, device_id=device.id, epoch=1, work_item_id="w",
                                      action={"type": "observe"}, status="completed", deadline=deadline)
                for ident, deadline in (("old", time.time() - devices.COMMAND_KEEP_SECONDS - 60), ("new", time.time()))])
    db.commit()
    devices.prune_commands(db)
    db.expire_all()
    assert db.get(PersonalDeviceCommand, "old") is None and db.get(PersonalDeviceCommand, "new") is not None

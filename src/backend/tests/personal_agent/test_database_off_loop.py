"""Personal Agent coroutines reach the database, and its row locks, only through worker threads: a lock
somebody holds for seconds must not stop the streams and requests of the whole process."""

import asyncio
import json
import sys
from types import SimpleNamespace

import pytest
from core.infra.crypto import encrypt_secret
from integrations.email.models import EmailConnection
from personal_agent.computer import human_control, live_stream, sandbox
from personal_agent.constants import MODULE_NAME
from personal_agent.context import AgentContext
from personal_agent.delivery import delivery
from personal_agent.models import PersonalAgent, PersonalWorkItem
from personal_agent.tasks import approvals
from personal_agent.tasks.execution import current_execution
from personal_agent.tools import email, tools
from sqlalchemy import event
from tests.infra.test_no_session_on_event_loop import _backend_modules, _indirect_violations
from tests.personal_agent_db_support import patch_pa_db
from tests.test_personal_agent import personal_agent_on, sessions, start_run  # noqa: F401

def test_no_coroutine_calls_a_helper_that_opens_a_session():
    assert _indirect_violations(_backend_modules(), ("personal_agent/",)) == []


@pytest.fixture
def world(sessions, monkeypatch):  # noqa: F811
    """A running task, and the statements executed on the event loop's thread."""
    patch_pa_db(monkeypatch, sessions, approvals, delivery, email, sandbox, tools, "personal_agent.tools.task_files")
    with sessions() as db:
        task = AgentContext(db, "owner").tasks.submit("Send the report", "task")["id"]
        start_run(db, task, lease=300)
        db.add(EmailConnection(user_id="owner", email_address="me@example.org", status="connected",
                               secret_enc=encrypt_secret("pw"), imap_host="i", imap_port=1, imap_security="tls",
                               smtp_host="s", smtp_port=1, smtp_security="tls"))
        agent = db.query(PersonalAgent).one()
        agent.computer_status = "ready"
        db.commit()
        ident, box = agent.id, agent.sandbox_session_id
        engine = db.get_bind()
    on_loop = []

    def watch(_conn, _cursor, sql, *_):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        on_loop.append((sys._getframe(1).f_code.co_name, sql[:60]))

    event.listen(engine, "before_cursor_execute", watch)
    yield SimpleNamespace(sessions=sessions, task=task, agent=ident, box=box, on_loop=on_loop)
    event.remove(engine, "before_cursor_execute", watch)
    current_execution.set(None)


async def test_mail_tools_and_the_approval_gate(world, monkeypatch):
    class Smtp:
        def __init__(self, *_a, **_k): pass
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def login(self, *_): pass
        def send_message(self, _message): return {}

    monkeypatch.setattr(email.smtplib, "SMTP_SSL", Smtp)
    monkeypatch.setattr(email, "list_messages", lambda *_: [])
    monkeypatch.setattr(approvals, "preapproved", lambda *_: True)
    toolkit = []
    await asyncio.to_thread(email.register_email_tools, toolkit, world.task, "owner")
    functions = {tool.name: tool._func for tool in toolkit}
    await functions["pa_email_list"]()
    sent = json.loads((await functions["pa_email_send"]("you@example.org", "Hi", "Text")).content[0].text)
    assert sent["status"] == "sent" and world.on_loop == []
    with world.sessions() as db:
        [receipt] = db.get(PersonalWorkItem, world.task).checkpoint["action_receipts"].values()
        assert receipt["status"] == "sent"


async def test_a_profile_is_assembled_in_a_worker_thread_and_keeps_its_execution_fence(world):
    from core.harness.registry import AgentProfile, register_agent_profile
    from core.llm.factory.tools.native import native_tools
    from personal_agent import extension

    register_agent_profile(MODULE_NAME, AgentProfile(system_prompt=extension._system_prompt,
                           register_tools=extension._register_tools, hooks=extension._hooks))
    request = SimpleNamespace(profile=MODULE_NAME, profile_ref=world.task, current_user_id="owner", run_id="run",
                              chat_id="chat", sandbox_session_id=world.box, enabled_mcp_ids=[])
    names = ("_api_scope", "_eval_scope", "_interactive", "_is_channel_run", "_log", "_proj_scope", "_sbx_sess",
             "_shared_subagent_cfg", "_turbo_code_exec", "allowed_skill_dirs", "enabled_mcp_keys", "loaded_skill_ids",
             "loader", "skill_ids_to_register")

    class Toolkit(list):
        plugin_runtime = None

    toolkit = Toolkit()
    await native_tools(request, toolkit=toolkit, **dict.fromkeys(names))
    assert {"pa_report", "pa_deliver", "Bash"} <= {tool.name for tool in toolkit} and world.on_loop == []
    with world.sessions() as db:
        running = db.get(PersonalWorkItem, world.task).run_id
    # Bound while registering, in another thread: the tools of this run are fenced to its Assignment.
    assert current_execution.get()[:2] == (world.task, running)


async def test_the_computer_and_its_takeover(world, monkeypatch):
    from core.infra.ephemeral import LocalEphemeralState

    cache = LocalEphemeralState()
    monkeypatch.setattr(human_control, "get_ephemeral_state", lambda: cache)
    monkeypatch.setattr(live_stream, "get_ephemeral_state", lambda: cache)
    provider = sandbox.PersonalSandboxProvider.__new__(sandbox.PersonalSandboxProvider)
    provider._sessions = {}
    monkeypatch.setattr(provider, "_make_config", lambda: SimpleNamespace(headers={}), raising=False)
    connected = []

    async def lock(_session): return asyncio.Lock()
    async def alive(_sandbox): pass
    async def connect(ident, connection_config, skip_health_check):
        connected.append(connection_config.headers["X-EXECD-ACCESS-TOKEN"])
        return SimpleNamespace(id=ident)

    monkeypatch.setattr(provider, "_get_session_lock", lock, raising=False)
    monkeypatch.setattr(provider, "_check_alive", alive, raising=False)
    monkeypatch.setitem(sys.modules, "opensandbox", SimpleNamespace(Sandbox=SimpleNamespace(connect=connect)))
    with world.sessions() as db:
        db.get(PersonalAgent, world.agent).sandbox_id = "computer"
        db.commit()
    world.on_loop.clear()  # this test's own statements
    for _ in range(2):
        provider._sessions.clear()
        await provider._get_or_create_session(world.box, "owner")
    # The access token is made once and read afterwards.
    assert len(set(connected)) == 1 and len(connected) == 2
    db = world.sessions()
    svc = AgentContext(db, "owner")
    token = (await human_control.begin(svc))["token"]
    assert (await live_stream.ticket(svc, token))["ticket"]
    assert (await human_control.end(svc, token))["released"]
    db.close()
    assert world.on_loop == []


async def test_a_delivery(world, monkeypatch):
    async def get_file(*_a, **_k): return b"content"
    storage = SimpleNamespace(upload_bytes=lambda content, key: key, delete=lambda key: None)
    monkeypatch.setattr(delivery, "get_personal_sandbox_provider", lambda: SimpleNamespace(get_file=get_file))
    monkeypatch.setattr("core.files.storage.get_storage", lambda: storage)
    await delivery.build(world.task, "owner")("one", path="/workspace/a.txt")
    assert world.on_loop == []

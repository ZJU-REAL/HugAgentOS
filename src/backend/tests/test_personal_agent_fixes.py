"""Personal Agent usability fixes: approvals, schedules, recovery, run limits and final answers."""
import personal_agent.tasks.guards as _pa_guards
from types import SimpleNamespace

import pytest

from personal_agent.models import PersonalWorkItem
from personal_agent.context import AgentContext
from personal_agent.tasks import approvals
from personal_agent.tools import task_files, tools
from tests.personal_agent_db_support import patch_pa_db
from tests.test_personal_agent import owned, personal_agent_on, sessions, start_run, task_tools  # noqa: F401  (shared fixtures)
from tests.test_personal_agent_worker import launched, report, settle, world  # noqa: F401
import time
from core.foundation.db.models import ChatMessage
from sqlalchemy import select


def test_task_scope_allows_same_action_class_but_never_email(sessions, monkeypatch):
    patch_pa_db(monkeypatch, sessions, approvals, tools, task_files)
    with owned(sessions) as (db, service):
        row = start_run(db, service.tasks.submit("Use my computer", "one")["id"])
        click = {"kind": "computer.action", "target": "device:a", "action": {"type": "click", "x": 1, "y": 1}}
        digest, pending = approvals.authorize(row.id, "owner", click)
        assert pending["pending_approval"]
        db.refresh(row); row.status = "waiting"; db.commit()
        approvals.approve(service, row.id, digest, True, scope="task")
        start_run(db, row.id)
        other = {**click, "action": {"type": "scroll", "amount": 3}}
        assert approvals.authorize(row.id, "owner", other)[1] is None
        # Another target is a different scope and still needs approval.
        assert approvals.authorize(row.id, "owner", {**click, "target": "device:b"})[1]["pending_approval"]
        email = {"kind": "email.send", "to": "a@example.test"}
        db.refresh(row)
        row.checkpoint = {**row.checkpoint, "pending_approval": {"id": "e" * 64, "action": email}}
        row.status = "waiting"; db.commit()
        with pytest.raises(ValueError): approvals.approve(service, row.id, "e" * 64, True, scope="task")


def test_rejected_action_returns_to_model_instead_of_cancelling(sessions, monkeypatch):
    patch_pa_db(monkeypatch, sessions, approvals, tools, task_files)
    with owned(sessions) as (db, service):
        row = start_run(db, service.tasks.submit("Create chat", "one")["id"])
        action = {"kind": "hugagent.session", "target": "cloud", "operation": "chat.create", "args": {"title": "x"}}
        digest, _ = approvals.authorize(row.id, "owner", action)
        db.refresh(row); row.status = "waiting"; db.commit()
        view = approvals.approve(service, row.id, digest, False)
        assert view["status"] == "queued" and not view["pending_approval"]
        start_run(db, row.id)
        assert approvals.authorize(row.id, "owner", action)[1]["status"] == "rejected"
        # A retry with a new CLI request key is the same action and stays rejected.
        assert approvals.authorize(row.id, "owner", {**action, "request_key": "new"})[1]["status"] == "rejected"
        assert approvals.authorize(row.id, "owner", {**action, "args": {"title": "y"}})[1]["pending_approval"]


def test_runaway_detection_and_final_cleanup():
    from personal_agent.tasks.runtime import runaway, clean_final
    loop = "\n".join(["Let me check the operation list and see what is pending now."] * 4)
    assert runaway(loop)
    assert not runaway("短回答。\n" * 3)
    assert runaway("x" * 30001)
    leaked = "I have enough information. Let me finalize.\n\n---\n\n## 今日头条\n1. 新闻"
    assert clean_final(leaked, "帮我搜一下今天的新闻") == "## 今日头条\n1. 新闻"
    assert clean_final("The email connector is off.\n\n## 结果\n无法查看", "看看我的邮件") == "## 结果\n无法查看"
    assert clean_final("Plain English answer.", "Find news") == "Plain English answer."


def test_cli_hides_server_commands_without_server(capsys):
    from hugagent_cli import main as cli
    assert cli.main(["onboard"]) == 2
    assert "lightweight client" in capsys.readouterr().err
    assert "onboard" not in cli.parser().description


def test_pending_approval_blocks_other_tools_until_user_decides(sessions, monkeypatch):
    patch_pa_db(monkeypatch, sessions, tools, task_files)
    with sessions() as db:
        row = start_run(db, AgentContext(db, "owner").tasks.submit("Use computer", "one")["id"])
        row.checkpoint = {"pending_approval": {"id": "a" * 64, "action": {"kind": "computer.action"}}}
        db.commit()
    with pytest.raises(PermissionError, match="waits for user approval"): _pa_guards.owned_task(row.id, "owner")
    assert _pa_guards.owned_task(row.id, "owner", allow_pending=True)["run_id"] == "run"


def test_screen_match_tolerates_clock_but_not_navigation():
    from PIL import Image, ImageDraw
    from personal_agent.device_link import driver
    base = Image.new("RGB", (1280, 800), "white")
    clock = base.copy(); ImageDraw.Draw(clock).rectangle((1220, 0, 1280, 20), fill="black")
    page = base.copy(); ImageDraw.Draw(page).rectangle((0, 100, 1280, 700), fill="black")
    action = {"observation_id": "old", "expected_signature": driver.signature(base)}
    assert driver.same_screen(action, {"observation_id": "new", "signature": driver.signature(clock)})
    assert not driver.same_screen(action, {"observation_id": "new", "signature": driver.signature(page)})
    assert not driver.same_screen({"observation_id": "old"}, {"observation_id": "new", "signature": driver.signature(base)})


async def test_old_screenshots_are_pruned_from_context():
    from agentscope.message import DataBlock, Msg, TextBlock, ToolResultBlock
    from personal_agent.computer.screenshot_pruning import screenshot_pruning_hook, PLACEHOLDER
    from tests.orchestration.hook_support import make_adapter
    adapter = make_adapter(screenshot_pruning_hook())
    image = {"type": "base64", "media_type": "image/png", "data": "AAAA"}
    messages = [Msg(name="agent", role="assistant", content=[ToolResultBlock(id=str(i), name="pa_computer_read",
        output=[TextBlock(text="observation " + str(i)), DataBlock(source=image)])]) for i in range(4)]
    agent = SimpleNamespace(state=SimpleNamespace(context=messages))
    async def reasoning(**kwargs):
        if False:
            yield None
    async for _ in adapter.on_reasoning(agent, {}, reasoning):
        pass
    messages = agent.state.context
    outputs = [m.content[0].output for m in messages]
    assert [o[1].text for o in outputs[:2]] == [PLACEHOLDER, PLACEHOLDER]
    assert all(isinstance(o[1], DataBlock) for o in outputs[2:])
    assert outputs[0][0].text == "observation 0"
    before = [m.model_dump() for m in messages]
    async for _ in adapter.on_reasoning(agent, {}, reasoning):
        pass
    assert [m.model_dump() for m in agent.state.context] == before


def test_final_answer_always_links_files_from_this_run():
    from personal_agent.tasks.runtime import with_exports
    exports = [{"run_id": "r1", "name": "old.txt", "url": "/api/files/a"}, {"run_id": "r2", "name": "note.txt", "url": "/api/files/b"},
               {"run_id": "r2", "name": "shown.txt", "url": "/api/files/c"}]
    out = with_exports("文件已导出。见 [shown](/api/files/c)", exports, "r2")
    assert "[note.txt](/api/files/b)" in out and "old.txt" not in out and out.count("/api/files/c") == 1


def test_settings_are_validated(sessions):
    with owned(sessions) as (db, svc):
        svc.identity.ensure()
        assert svc.identity.configure({"name": " 小助手 ", "avatar": "preset:fox"})["config"]["name"] == "小助手"
        assert svc.identity.configure({"avatar": "data:image/png;base64,iVBORw0KGgo="})["config"]["avatar"].startswith("data:image/png")
        assert svc.identity.configure({"concurrency": 5, "timezone": "America/Los_Angeles"})["config"]["timezone"] == "America/Los_Angeles"
        for patch in ({"avatar": "https://example.com/a.png"}, {"avatar": "preset:unknown"}, {"name": " "},
                      {"concurrency": 0}, {"timezone": "Mars/Base"}):
            with pytest.raises(ValueError): svc.identity.configure(patch)


def test_schedule_is_not_duplicated_and_scheduled_run_cannot_schedule(sessions, monkeypatch):
    from personal_agent.scheduling import schedules
    patch_pa_db(monkeypatch, sessions, tools, task_files)
    with sessions() as db:
        AgentContext(db, "owner").identity.ensure()
        first = schedules.create(db, "owner", "Mail", "Check my mail", cron="0 8 * * *")
        again = schedules.create(db, "owner", "Mail", "Remind me about mail", cron="0 8 * * *")
        assert again["id"] == first["id"] and again["existing"]
        schedules.fire_due(db, now=4102444800)
        task = next(t for t in AgentContext(db, "owner").tasks.list() if t["goal"].startswith("【定时任务"))
        start_run(db, task["id"])

    monkeypatch.setattr("personal_agent.tools.email.register_email_tools", lambda *a: None)
    monkeypatch.setattr("personal_agent.computer.computer.register_computer_tools", lambda *a: None)
    functions = task_tools(task["id"])
    assert "pa_schedule_list" in functions
    assert "pa_schedule_create" not in functions and "pa_schedule_delete" not in functions


@pytest.mark.parametrize("decided", [False, True])
async def test_a_run_waiting_on_its_approval_does_not_also_ask_in_words(sessions, world, monkeypatch, decided):
    """The run requested an approval and also reported blocked with "please approve". Deciding the
    approval while the run is ending answers that question: the task runs again instead of waiting
    for a reply (which would void the approval)."""
    patch_pa_db(monkeypatch, sessions, approvals, tools, task_files)
    action = {"kind": "computer.steps", "target": "device:d1", "app": "TextEdit", "window": "1:2",
              "snapshot_id": "s00000001", "steps": [{"type": "type", "element": "s00000001:1", "text": "hi"}]}
    task_id, asg_id, run_id = await launched(world, "Type into the note", "one")
    digest, _ = approvals.authorize(task_id, "owner", action)

    def approve():
        with sessions() as db:
            approvals.approve(AgentContext(db, "owner"), task_id, digest, True)
    if decided: approve()
    await report(world, task_id, "blocked", "Waiting for approval", "请批准这次在 TextEdit 正文输入的操作")
    if not decided: approve()
    await settle(world, asg_id, run_id)
    with sessions() as db:
        row = db.get(PersonalWorkItem, task_id)
        assert row.status == "queued" and digest in row.checkpoint["approved_action_payloads"]
        assert not row.checkpoint.get("pending_question") and not row.checkpoint.get("task_wait_reason")


def test_live_stream_drops_input_while_watching():
    import struct
    from personal_agent.computer.live_stream import ClientFilter
    handshake = b"RFB 003.008\n" + b"\x01" + b"\x01"
    request = struct.pack(">BBHHHH", 3, 1, 0, 0, 1280, 800)
    key = struct.pack(">BBxxI", 4, 1, 0x61)
    pointer = struct.pack(">BBHH", 5, 1, 10, 10)
    paste = struct.pack(">BxxxI", 6, 2) + b"hi"
    encodings = struct.pack(">BxH", 2, 2) + struct.pack(">ii", 7, 0)
    stream = handshake + encodings + request + key + pointer + paste + request
    watch = ClientFilter(control=False)
    # Bytes may arrive split anywhere.
    out = b"".join(watch.feed(stream[i:i + 5]) for i in range(0, len(stream), 5))
    assert out == handshake + encodings + request + request
    assert ClientFilter(control=True).feed(stream) == stream
    with pytest.raises(ValueError): ClientFilter(control=False).feed(handshake + b"\x63")


def test_front_turn_knows_its_own_cloud_computer():
    # An empty device list once made the agent deny having a cloud computer.
    from personal_agent.conversation.router.context import COMPUTER
    from personal_agent.sessions.session_tool import describe
    assert "cloud computer" in COMPUTER and "browser" in COMPUTER and "pa_task_create" in COMPUTER
    assert "never your own cloud computer" in describe(False)


def test_interrupted_task_resumes_only_without_unconfirmed_effects(sessions, monkeypatch):
    # Tasks a previous version ran have no Assignment; recovery treats them as interrupted runs.
    from personal_agent.tasks import worker as module
    from personal_agent.worker import executor
    patch_pa_db(monkeypatch, sessions, executor)
    with sessions() as db:
        service = AgentContext(db, "owner")
        safe = start_run(db, service.tasks.submit("Read only", "one")["id"])
        risky = start_run(db, service.tasks.submit("Send mail", "two")["id"])
        risky.checkpoint = {"action_receipts": {"a": {"status": "uncertain"}}}
        for row in (safe, risky): row.lease_until = time.time() - 1
        db.commit()
    executor.Executor().recover()
    with sessions() as db:
        assert db.get(PersonalWorkItem, safe.id).status == "queued"
        assert db.get(PersonalWorkItem, risky.id).status == "waiting"
        notices = [m["content"] for m in AgentContext(db, "owner").conversation.list() if m["role"] == "assistant"]
        assert len(notices) == 1 and "Send mail" in notices[0]
        row = db.get(PersonalWorkItem, safe.id)
        row.checkpoint = {**row.checkpoint, "auto_resumes": module.MAX_AUTO_RESUMES}
        assert not module.resumable(row)


async def test_approval_while_run_is_ending_requeues_instead_of_completing(sessions, world, monkeypatch):
    patch_pa_db(monkeypatch, sessions, approvals, tools, task_files)
    action = {"kind": "computer.action", "target": "cloud", "action": {"type": "click", "x": 4, "y": 4}}
    task_id, asg_id, run_id = await launched(world, "Click the button", "one")
    # The tool asks, then the user approves while the model is still writing its reply.
    digest, _ = approvals.authorize(task_id, "owner", action)
    with sessions() as db:
        approvals.approve(AgentContext(db, "owner"), task_id, digest, True)
    await settle(world, asg_id, run_id)
    with sessions() as db:
        row = db.get(PersonalWorkItem, task_id)
        assert row.status == "queued" and row.owner is None
        assert not row.checkpoint.get("pending_approval") and not row.checkpoint.get("decided_during_run")
        assert row.checkpoint["approved_action_payloads"]


def test_schedule_validation_and_single_fire_per_occurrence(sessions):
    from personal_agent.scheduling import schedules
    with sessions() as db:
        AgentContext(db, "owner").identity.ensure()
        with pytest.raises(ValueError): schedules.create(db, "owner", "x", "y", cron="* * * * *")
        with pytest.raises(ValueError): schedules.create(db, "owner", "x", "y")
        with pytest.raises(ValueError): schedules.create(db, "owner", "x", "y", run_at="2000-01-01T08:00")
        daily = schedules.create(db, "owner", "Mail", "Check my mail", cron="0 8 * * *", timezone="America/Los_Angeles")
        assert daily["next_run"].endswith("-07:00") or daily["next_run"].endswith("-08:00")
        once = schedules.create(db, "owner", "Call", "Call Bob", run_at="2099-01-01T09:00")
        future = 4102444800 + 86400
        assert schedules.fire_due(db, now=future) == 2
        assert schedules.fire_due(db, now=future) == 0
        service = AgentContext(db, "owner")
        goals = sorted(task["goal"] for task in service.tasks.list())
        assert goals == ["【定时任务：Call，现在执行】Call Bob", "【定时任务：Mail，现在执行】Check my mail"]
        assert sorted(task["title"] for task in service.tasks.list()) == ["Call", "Mail"]
        left = schedules.listing(service.identity.agent().config)
        assert [item["id"] for item in left] == [daily["id"]] and once["id"] not in str(left)
        # The instruction is kept for the agent but not shown to the owner.
        kept = db.scalars(select(ChatMessage).where(ChatMessage.role == "user")).all()
        assert sorted((row.extra_data or {}).get("origin") for row in kept) == ["schedule", "schedule"]
        assert service.conversation.list() == []
        schedules.delete(db, "owner", daily["id"])
        assert schedules.listing(service.identity.agent().config) == []

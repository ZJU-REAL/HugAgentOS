"""The agent answers or delegates in its own turn; explicit task controls need no model."""
import json
import uuid
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
import pytest
from sqlalchemy import select, func
from sqlalchemy.orm import sessionmaker
from core.foundation.db.models import UserShadow, ChatMessage
from core.agent.context.model_steps import record_assistant_step, record_tool_result_step
from personal_agent.models import PersonalFrontTurn, PersonalMessageInbox, PersonalWorkItem
from personal_agent.context import AgentContext
from personal_agent.conversation.message_routing import admit, pending
from personal_agent.conversation.associations import instructions
from tests.test_personal_agent import owned, personal_agent_on  # noqa: F401  (module on, user permitted)
from tests.db_support import memory_engine
from tests.personal_agent_db_support import patch_pa_db
from personal_agent.constants import SCHEDULE_KEY_PREFIX, TURN_FAILED_REPLY


@pytest.fixture
def sessions(monkeypatch):
    engine = memory_engine()
    # Expire on commit like production: a tool that reads a row after its session closed must fail here.
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add_all([UserShadow(user_id=u, user_center_id=u, username=u) for u in ("owner", "other")]); db.commit()
    from personal_agent.conversation.router import context, reply, scheduler, steering, turn as router_turn
    from personal_agent.tools import front_access, front_memory
    patch_pa_db(monkeypatch, factory, context, reply, scheduler, steering, router_turn, front_access, front_memory)
    from core.runs import binding as run_binding

    @asynccontextmanager
    async def binding(**options):
        yield SimpleNamespace(run_id="run_" + uuid.uuid4().hex, owner="journal", chat_id=options["chat_id"])
    monkeypatch.setattr(run_binding, "durable_run_binding", binding)
    for name in ("PERSONAL_AGENT_LOCAL_VOLUME_ROOT", "PERSONAL_AGENT_VOLUME_ROOT"): monkeypatch.delenv(name, raising=False)
    yield factory
    engine.dispose()


def tools_for(ident, uid="owner"):
    from personal_agent.tools.front_tools import register_front_tools
    kit = []
    register_front_tools(kit, SimpleNamespace(profile_ref=ident, current_user_id=uid))
    return {tool.name: tool._func for tool in kit}


def result(response):
    block = response.content[0]
    return json.loads(block["text"] if isinstance(block, dict) else block.text)


def scripted(*steps):
    """A stand-in model: text deltas and tool calls, in order. A failing tool is reported, as to a model."""
    async def execute(plan, binding):
        tools = tools_for(plan["turn"].id)

        def model_step(block):
            plan["reply"].take("model_step", record_assistant_step([block], provider="p", model="m", protocol="openai"))
        for step in steps:
            if callable(step): await step(plan); continue
            if isinstance(step, str):
                plan["reply"].take("text_delta", step)
                model_step({"type": "text", "text": step}); continue
            name, args = step
            plan["reply"].take("tool_call", {"id": name, "name": name})
            status = "success"
            try: plan.setdefault("results", []).append(result(await tools[name](**args)))
            except Exception as exc:
                plan.setdefault("results", []).append({"error": type(exc).__name__}); status = "error"
            plan["reply"].take("tool_result", {"id": name, "status": status})
            model_step({"type": "tool_call", "id": name, "name": name, "input": json.dumps(args)})
            plan["reply"].take("model_step", record_tool_result_step(
                {"type": "tool_result", "id": name, "name": name, "output": [{"type": "text", "text": status}], "state": status}))
        plan["reply"].flush()
    return execute


def counting(*steps):
    """scripted(), counting model calls and keeping each call's plan."""
    calls = []
    inner = scripted(*steps)

    async def execute(plan, binding):
        calls.append(plan)
        await inner(plan, binding)
    return execute, calls


async def offline(plan, binding):
    """A model that cannot be reached."""
    raise RuntimeError("model offline")


def claim(owner="worker"):
    """The Turn a worker claims, and the message IDs of its Triggers in order; (None, []) when nothing is due."""
    from personal_agent.conversation.router import scheduler, triggers
    turn_id = scheduler.claim(owner)
    if turn_id is None: return None, []
    from core.foundation.db.engine import SessionLocal
    with SessionLocal() as db: return turn_id, [trigger.message_id for trigger in triggers.claimed(db, turn_id)]


async def turn(ident=None, execute=None, owner="worker"):
    """Claim and run one turn; ident, when given, must be its only Trigger. Returns its first Trigger."""
    from personal_agent.conversation.router import turn as router_turn
    turn_id, claimed = claim(owner)
    if ident: assert claimed == [ident]
    await router_turn.run_turn(turn_id, owner, execute)
    return claimed[0]


def prepared(turn_id, owner):
    """The plan of a claimed turn, as run_turn prepares it."""
    from personal_agent.conversation.router import turn as router_turn
    return router_turn._prepare(turn_id, owner)


@contextmanager
def acting(turn_id, owner):
    """Tools called inside act for this claimed turn. Gives its plan."""
    from personal_agent.conversation.router import turn as router_turn
    plan = prepared(turn_id, owner)
    token = router_turn.current_turn.set(plan["turn"])
    try: yield plan
    finally: router_turn.current_turn.reset(token)


def expire(factory, turn_id, **changes):
    """Interrupt a turn: its lease ends (or another worker owns it)."""
    with factory() as db:
        row = db.get(PersonalFrontTurn, turn_id)
        for name, value in ({"lease_until": 0} if not changes else changes).items(): setattr(row, name, value)
        db.commit()


def end(factory, turn_id):
    """A turn finished elsewhere: its lease no longer holds the owner's other Triggers."""
    with factory() as db:
        db.get(PersonalFrontTurn, turn_id).status = "done"
        for row in db.scalars(select(PersonalMessageInbox).where(PersonalMessageInbox.turn_id == turn_id)): row.status = "done"
        db.commit()


def reply_of(db, ident):
    from personal_agent.conversation.router.turn import reply_id
    return db.get(ChatMessage, reply_id(ident))


def test_message_admission_is_idempotent_without_creating_a_task(sessions):
    with owned(sessions) as (db, svc):
        one = admit(svc, "检查服务器", "key")
        assert one == admit(svc, "检查服务器", "key") and one["status"] == "pending"
        assert not svc.tasks.list() and len(svc.conversation.list()) == 1
        with pytest.raises(ValueError): admit(svc, "检查另一服务器", "key")
        assert db.scalar(select(func.count()).select_from(PersonalMessageInbox)) == 1
        assert pending(svc) == [one]


def test_task_card_controls_apply_at_once_without_a_turn(sessions):
    with owned(sessions) as (db, svc):
        a = svc.tasks.submit("部署 HugAgentOS", "a")["id"]; b = svc.tasks.submit("规划清迈旅行", "b")["id"]
        new = admit(svc, "写部署文档", "new", work_item_ids=[a], intent="new")
        update = admit(svc, "用 feature/demo 分支", "update", work_item_ids=[a], intent="update")
        paused = admit(svc, "先停", "pause", work_item_ids=[b], intent="pause")
        assert {new["status"], update["status"], paused["status"]} == {"done"} and pending(svc) == []
        assert a in new["work_item_ids"] and len(svc.tasks.list()) == 3
        assert instructions(db, svc.identity.agent().chat_id, a) == ["用 feature/demo 分支"]
        assert db.get(PersonalWorkItem, b).status == "waiting"
        assert svc.conversation.list()[-1]["role"] == "assistant" and "规划清迈旅行" in svc.conversation.list()[-1]["content"]


def test_resume_never_approves_a_pending_action(sessions):
    with owned(sessions) as (db, svc):
        a = svc.tasks.submit("发送文件", "a")["id"]
        row = db.get(PersonalWorkItem, a); row.status = "waiting"; row.checkpoint = {"pending_approval": {"id": "p", "action": {"kind": "email.send"}}}; db.commit()
        count = len(svc.conversation.list())
        with pytest.raises(ValueError): admit(svc, "继续发邮件", "one", work_item_ids=[a], intent="resume")
        assert db.get(PersonalWorkItem, a).status == "waiting" and db.get(PersonalWorkItem, a).checkpoint["pending_approval"]
        assert len(svc.conversation.list()) == count


def test_foreign_tasks_and_replies_are_rejected(sessions):
    with sessions() as db:
        foreign = AgentContext(db, "other").tasks.submit("私有部署", "other")["id"]
        svc = AgentContext(db, "owner")
        with pytest.raises(LookupError): admit(svc, "停止", "one", work_item_ids=[foreign], intent="cancel")
        mine = admit(svc, "你好", "hello")
        with pytest.raises(LookupError): admit(AgentContext(db, "other"), "查询", "x", reply_to=mine["message_id"])
        assert db.get(PersonalWorkItem, foreign).status == "queued"


async def test_the_reply_streams_into_the_conversation(sessions):
    seen = {}

    async def look(plan):
        with sessions() as db: seen["rows"] = AgentContext(db, "owner").conversation.list()
    with sessions() as db: entry = admit(AgentContext(db, "owner"), "讲个笑话", "joke")

    async def execute(plan, binding):
        plan["reply"].take("text_delta", "从前有")
        plan["reply"].flush()
        await look(plan)
        plan["reply"].take("text_delta", "一只猫。")
    await turn(entry["message_id"], execute)
    partial = seen["rows"][-1]
    assert partial["streaming"] and partial["content"] == "从前有"
    with sessions() as db: assert reply_of(db, entry["message_id"]).content == "从前有一只猫。"


async def test_continue_in_the_conversation_cannot_approve_an_action(sessions):
    with owned(sessions) as (db, svc):
        a = svc.tasks.submit("发送文件", "a")["id"]
        row = db.get(PersonalWorkItem, a); row.status = "waiting"; row.checkpoint = {"pending_approval": {"id": "p", "action": {}}}; db.commit()
        entry = admit(svc, "继续发吧", "go")
    execute, calls = counting(("pa_task_control", {"task_id": a, "action": "resume"}), "需要你在审批卡片里批准。")
    await turn(entry["message_id"], execute)
    assert calls[0]["results"] == [{"error": "ValueError"}]
    with sessions() as db: assert db.get(PersonalWorkItem, a).checkpoint["pending_approval"]


async def test_tools_stop_when_another_worker_owns_the_turn(sessions):
    from personal_agent.conversation.router import turn as router_turn
    with sessions() as db: admit(AgentContext(db, "owner"), "做个计划", "plan")
    turn_id, _ = claim("old")
    with acting(turn_id, "old") as plan:
        expire(sessions, turn_id, owner="new")
        with pytest.raises(router_turn.TurnLost): await tools_for(turn_id)["pa_task_create"](goal="计划")
    with sessions() as db: assert not AgentContext(db, "owner").tasks.list()
    assert not router_turn.finish(plan["turn"], plan["reply"])


async def test_a_failed_turn_tells_the_user(sessions):
    with sessions() as db: entry = admit(AgentContext(db, "owner"), "你好", "hi")
    await turn(entry["message_id"], offline)
    with sessions() as db:
        assert db.get(PersonalMessageInbox, entry["message_id"]).status == "failed"
        assert reply_of(db, entry["message_id"]).content == TURN_FAILED_REPLY


async def test_turns_of_one_owner_run_in_order(sessions):
    from personal_agent.conversation.router import turn as router_turn
    with sessions() as db: admit(AgentContext(db, "owner"), "第一条", "one")
    first, _ = claim("a")
    # The second message arrives while the first turn runs: it waits for the next turn.
    with sessions() as db: two = admit(AgentContext(db, "owner"), "第二条", "two")
    assert claim("b") == (None, [])
    await router_turn.run_turn(first, "a", scripted("收到第一条"))
    assert claim("b")[1] == [two["message_id"]]


def test_turn_context_has_rules_tasks_and_the_conversation(sessions):
    from personal_agent.conversation.router import context as front
    with sessions() as db:
        svc = AgentContext(db, "owner"); a = svc.tasks.submit("部署服务器 Alpha", "a")["id"]
        svc.tasks.complete(a, "部署完成", {})
        first = admit(svc, "你好", "hi")
        svc.conversation.append(svc.identity.agent(), "assistant", "你好！", None, reply_to=first["message_id"]); db.commit()
        entry = admit(svc, "那个部署怎么样了", "status")
        prompt = front.system_prompt(entry["message_id"]) + front.turn_context(entry["message_id"])
        rows = front.history(db, entry["message_id"])
    assert "Conversation Rules" in prompt and a in prompt and "部署服务器 Alpha" in prompt
    assert rows[-1] == {"role": "user", "content": "那个部署怎么样了"}
    assert rows[0]["role"] == "user" and "[Task result: 部署服务器 Alpha]\n部署完成" in rows[0]["content"]
    assert all(x["role"] != y["role"] for x, y in zip(rows, rows[1:]))


async def test_long_or_unreported_results_reach_the_user_unchanged(sessions):
    from personal_agent.conversation.router.triggers import LONG_RESULT
    with owned(sessions) as (db, svc):
        a = svc.tasks.submit("写长报告", "a")["id"]; b = svc.tasks.submit("短问题", "b")["id"]
        svc.tasks.complete(a, "长" * (LONG_RESULT + 1), {})
        assert svc.conversation.list()[-1]["content"] == "长" * (LONG_RESULT + 1) and not pending(svc)
        svc.tasks.complete(b, "短结果", {})
        [event] = pending(svc)
    await turn(event["message_id"], offline)
    with sessions() as db: assert AgentContext(db, "owner").conversation.list()[-1]["content"] == "短结果"


async def test_only_a_scheduled_result_may_stay_quiet(sessions):
    with owned(sessions) as (db, svc):
        asked = svc.tasks.submit("查快递", "asked")["id"]; watch = svc.tasks.submit("检查价格是否低于 100", SCHEDULE_KEY_PREFIX + "s:1")["id"]
        svc.tasks.complete(asked, "快递已签收", {})
        [first] = pending(svc)
    # A requested result has no way to stay quiet: the tool refuses it.
    execute, calls = counting(("pa_stay_quiet", {"reason": "无"}), "快递已经签收了。")
    await turn(first["message_id"], execute)
    assert calls[0]["results"] == [{"error": "PermissionError"}]
    with owned(sessions) as (db, svc):
        svc.tasks.complete(watch, "价格仍为 120", {})
        [second] = pending(svc)
    await turn(second["message_id"], scripted(("pa_stay_quiet", {"reason": "价格没变"})))
    with owned(sessions) as (db, svc):
        assert [m["content"] for m in svc.conversation.list() if m["role"] == "assistant"] == ["快递已经签收了。"]
        assert db.get(PersonalMessageInbox, second["message_id"]).decision["quiet"]


async def test_message_turns_cannot_stay_quiet_and_reports_cannot_change_tasks(sessions):
    with owned(sessions) as (db, svc):
        a = svc.tasks.submit("查", "a")["id"]
        admit(svc, "你好", "hi")
    # The tool list is the same every turn (prompt cache); the tool itself refuses a message turn.
    first, _ = claim("w")
    assert "pa_stay_quiet" in tools_for(first)
    # The result arrives while the message's turn runs, so it gets a turn of its own.
    with sessions() as db: AgentContext(db, "owner").tasks.complete(a, "结果", {})
    end(sessions, first)
    with sessions() as db: event = pending(AgentContext(db, "owner"))[0]["message_id"]
    turn_id, claimed = claim("w2")
    assert claimed == [event]
    with acting(turn_id, "w2"), pytest.raises(PermissionError):
        await tools_for(turn_id)["pa_task_create"](goal="新任务")


async def test_im_messages_get_the_finished_reply_and_the_task_report_back_in_im(sessions):
    origin = {"channel_id": "bot", "channel_type": "lark", "msg": {"text": "hi"}, "placeholder_id": None}
    with sessions() as db:
        entry = admit(AgentContext(db, "owner"), "查一下天气", "im", extra={"origin": "channel", "channel_origin": origin})
    seen = {}

    async def look(plan):
        with sessions() as db: seen["streaming"] = (reply_of(db, plan["turn"].head).extra_data or {}).get("channel_delivery")
    await turn(entry["message_id"], scripted(("pa_task_create", {"goal": "查北京天气", "title": "查天气"}), look, "好的，我去查。"))
    assert seen["streaming"] is None  # A reply still being written is never sent to IM.
    with sessions() as db:
        delivery = reply_of(db, entry["message_id"]).extra_data["channel_delivery"]
        assert delivery["status"] == "pending" and delivery["origin"] == origin
        svc = AgentContext(db, "owner"); [task] = svc.tasks.list()
        svc.tasks.complete(task["id"], "晴，25°C", {})
        [event] = pending(svc)
    await turn(event["message_id"], scripted("天气查好了：晴，25°C。"))
    with sessions() as db:
        assert reply_of(db, event["message_id"]).extra_data["channel_delivery"]["origin"] == origin


async def test_history_shows_the_tool_calls_each_reply_made(sessions):
    """A reply that only claims an action must not read like one that performed it."""
    from personal_agent.conversation.router import context as front
    with sessions() as db: start = admit(AgentContext(db, "owner"), "查一下天气", "weather")
    await turn(start["message_id"], scripted(("pa_task_create", {"goal": "查北京天气", "title": "查天气"}), "已开始查天气。"))
    with sessions() as db: claim = admit(AgentContext(db, "owner"), "天气先暂停", "pause")
    await turn(claim["message_id"], scripted("好的，已暂停。"))
    with sessions() as db:
        last = admit(AgentContext(db, "owner"), "现在怎么样", "now")
        rows = front.history(db, last["message_id"])
    blocks = [block for row in rows if isinstance(row["content"], list) for block in row["content"]]
    assert [block.get("name") for block in blocks if block.get("type") == "tool_call"] == ["pa_task_create"]
    assert rows[-1] == {"role": "user", "content": "现在怎么样"}


@pytest.fixture
def fresh(sessions, monkeypatch, tmp_path):
    """A new agent whose workspace volume is configured."""
    monkeypatch.setenv("PERSONAL_AGENT_LOCAL_VOLUME_ROOT", str(tmp_path))
    with sessions() as db: agent_id = AgentContext(db, "owner").identity.ensure()["id"]
    return tmp_path / agent_id / "workspace"


async def test_a_new_agent_hatches_once_and_greets_first(sessions, fresh):
    from personal_agent.conversation.router import context as front
    from personal_agent.conversation.router.triggers import HATCH, hatch
    with owned(sessions) as (db, svc):
        assert hatch(svc) and not hatch(svc)
        [entry] = pending(svc)
        # The hatch is for the agent: the user sees only the greeting.
        assert svc.conversation.list() == []
    seen = {}

    async def look(plan):
        seen["prompt"], seen["history"] = front.system_prompt(plan["turn"].id) + front.turn_context(plan["turn"].message_ids), plan["history"]
    await turn(entry["message_id"], scripted(look, "你好，我是 Hugo。"))
    assert "# Bootstrap Pending" in seen["prompt"] and "## /workspace/BOOTSTRAP.md" in seen["prompt"]
    assert seen["history"] == [{"role": "user", "content": HATCH}]
    with sessions() as db:
        [reply] = AgentContext(db, "owner").conversation.list()
        assert reply["role"] == "assistant" and reply["content"] == "你好，我是 Hugo。"
        # The next turn still sees the hatch, so the greeting is not dropped from its history.
        second = admit(AgentContext(db, "owner"), "叫我阿伦", "name")
        hatch, greeting = front.history(db, second["message_id"])[:2]
        assert hatch == {"role": "user", "content": HATCH} and greeting["role"] == "assistant"
    assert "# Bootstrap Pending" in front.system_prompt(second["message_id"]) + front.turn_context(second["message_id"])
    # Once the agent records the user, the platform removes BOOTSTRAP.md and turns are ordinary again.
    (fresh / "USER.md").write_text("- 总是称呼用户为阿伦\n", encoding="utf-8")
    assert "Bootstrap Pending" not in front.system_prompt(second["message_id"]) + front.turn_context(second["message_id"])
    assert not (fresh / "BOOTSTRAP.md").exists()


def test_an_agent_with_a_conversation_never_hatches(sessions, fresh):
    from personal_agent.conversation.router.triggers import hatch
    with owned(sessions) as (db, svc):
        admit(svc, "你好", "hi")
        assert not hatch(svc) and len(pending(svc)) == 1


async def test_retried_turn_does_not_start_the_same_task_twice(sessions):
    from personal_agent.conversation.router import turn as router_turn
    with sessions() as db: entry = admit(AgentContext(db, "owner"), "调研三款笔记软件", "research")
    ident = entry["message_id"]
    turn_id, _ = claim("crashed")
    with acting(turn_id, "crashed"):
        await tools_for(turn_id)["pa_task_create"](goal="对比三款笔记软件", title="笔记软件")
    expire(sessions, turn_id)
    # The new worker takes over the same Turn, with the same Triggers.
    assert claim("worker") == (turn_id, [ident])
    await router_turn.run_turn(turn_id, "worker", scripted(("pa_task_create", {"goal": "对比三款笔记软件", "title": "笔记软件"}), "已经开始调研。"))
    with sessions() as db:
        assert len(AgentContext(db, "owner").tasks.list()) == 1
        assert db.get(PersonalFrontTurn, turn_id).attempts == 2
        assert reply_of(db, ident).content == "已经开始调研。"

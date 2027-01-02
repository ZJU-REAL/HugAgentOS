"""Proactive checks in the agent's own turn: the prompts, the one task a check starts, and how a summary is settled.

The scheduling side (when a check is due, the leads, the told record) and the task side (what a
proactive task may do) have their own tests. Nothing of them is replaced here: the `agent` fixture
only records what a settled summary hands to proactive_told.remember_told and first_summary_note.
"""
import time
import uuid

import pytest
from sqlalchemy import select

from core.foundation.db.models import ChatMessage
from personal_agent.context import AgentContext
from personal_agent.conversation.message_routing import admit
from personal_agent.identity.config import update_config
from personal_agent.models import PersonalAgent, PersonalMessageInbox, PersonalWorkItem
from personal_agent.conversation.router import context as front, kinds, scheduler
from personal_agent.scheduling import heartbeat, proactive_state, proactive_tasks, proactive_text, proactive_told, schedules
from tests.personal_agent_db_support import patch_pa_db
from tests.test_personal_agent import personal_agent_on  # noqa: F401  (module on, user permitted)
from tests.test_personal_agent_routing import claim, counting, end, offline, scripted, sessions, tools_for, turn  # noqa: F401
from personal_agent.constants import HEARTBEAT_KEY_PREFIX, PROACTIVE_RESTORED_KEY, PROACTIVE_RESTORED_NOTE, PROMPT_DIR

CHECKLIST = "# HEARTBEAT.md\n\n- 邮箱：有需要我回复的来信时，先起草回复，再告诉我\n- 任务：有失败的任务时告诉我原因\n"
FOUND = {"tasks": [{"ref": "task:pa_wi_12ab", "title": "周报", "reason": "邮箱授权过期"}], "runs": [], "chats": [], "mail": 4,
         "approvals": [], "waiting": [], "hollow": [], "open": [], "unanswered": 6, "changed": True}
def part(name):
    return (PROMPT_DIR / (name + ".system.md")).read_text(encoding="utf-8").strip()


@pytest.fixture
def agent(sessions, monkeypatch, tmp_path):
    """An agent with a workspace and a proactive list. Spies record what a settled summary remembers and
    which first-summary note it got. The agent has had its first summary, unless a test says otherwise
    (see first_summary_pending), so that a summary's text is exactly what the turn wrote."""
    patch_pa_db(monkeypatch, sessions, proactive_state)
    monkeypatch.setenv("PERSONAL_AGENT_LOCAL_VOLUME_ROOT", str(tmp_path))
    with sessions() as db:
        agent_id = AgentContext(db, "owner").identity.ensure()["id"]
        update_config(db, "owner", lambda config: config.update(timezone="UTC", heartbeat={**(config.get("heartbeat") or {}),
            "proactive": {**((config.get("heartbeat") or {}).get("proactive") or {}), "introduced": True}}))
    workspace = tmp_path / agent_id / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "HEARTBEAT.md").write_text(CHECKLIST, encoding="utf-8")
    state = {"factory": sessions, "agent_id": agent_id, "told": [], "noted": []}
    remember, note = proactive_told.remember_told, proactive_text.first_summary_note

    def remember_told(agent_id, refs, now=None, text=None):
        state["told"].append(list(refs))
        return remember(agent_id, refs, now, text=text)

    def first_summary_note(db, agent_id):
        state["noted"].append(note(db, agent_id))
        return state["noted"][-1]
    monkeypatch.setattr(proactive_told, "remember_told", remember_told)
    monkeypatch.setattr(proactive_text, "first_summary_note", first_summary_note)
    return state


@pytest.fixture
def factory(agent):
    return agent["factory"]


def check(factory, window="morning", found=None):
    """Admit one proactive check with given leads, as the scheduler does after its probe."""
    now = time.time()
    with factory() as db:
        agent = db.scalar(select(PersonalAgent).where(PersonalAgent.user_id == "owner"))
        ident = heartbeat.admit(db, agent, HEARTBEAT_KEY_PREFIX + "test:" + uuid.uuid4().hex, int(now), now,
                                window=window, found=found if found is not None else FOUND)
        db.commit()
    return ident


def run_now(factory, later=0):
    """A whole check as the user starts it by hand: the real probe finds the leads. The event's message ID."""
    with factory() as db: return heartbeat.run_now(db, "owner", now=time.time() + later)["message_id"]


def first_summary_pending(factory):
    with factory() as db:
        update_config(db, "owner", lambda config: config.update(heartbeat={**config["heartbeat"],
            "proactive": {**config["heartbeat"]["proactive"], "introduced": False}}))


def failed_task(factory, goal, reason):
    """A task of the user that failed: what the probe names as a lead. Its ID."""
    with factory() as db:
        ident = AgentContext(db, "owner").tasks.submit(goal, "asked:" + uuid.uuid4().hex)["id"]
        row = db.get(PersonalWorkItem, ident)
        row.status, row.result = "failed", reason
        db.commit()
    return ident


def owner_config(factory):
    with factory() as db:
        return db.scalar(select(PersonalAgent.config).where(PersonalAgent.user_id == "owner"))


def pending_event(db, exclude=None):
    stmt = select(PersonalMessageInbox).where(PersonalMessageInbox.status == "pending")
    if exclude is not None:
        stmt = stmt.where(PersonalMessageInbox.message_id != exclude)
    return db.scalars(stmt).one().message_id


def told(factory):
    """The refs stored as told, oldest first."""
    return [item["ref"] for item in (owner_config(factory).get("heartbeat") or {}).get("told") or []]


async def task_result(factory, report, goal="检查邮箱里要回复的来信\n(task:pa_wi_12ab) 周报失败", checkpoint=None):
    """A proactive check starts its task and the task reports. (task ID, the result event's message ID)."""
    await turn(check(factory), scripted(("pa_task_create", {"goal": goal, "title": "主动服务"})))
    with factory() as db:
        task = db.scalars(select(PersonalWorkItem).where(PersonalWorkItem.status != "completed")).one()
        AgentContext(db, "owner").tasks.complete(task.id, report, checkpoint or {})
        return task.id, pending_event(db)


def replies(factory):
    with factory() as db:
        rows = db.scalars(select(ChatMessage).where(ChatMessage.role == "assistant").order_by(ChatMessage.chat_seq)).all()
        return [(row.content, dict(row.extra_data or {})) for row in rows]


def stats(factory):
    return (owner_config(factory).get("heartbeat") or {}).get("stats") or {}


async def test_a_check_starts_one_task_whose_goal_ends_with_the_proactive_rules(factory):
    execute, calls = counting(("pa_task_create", {"goal": "检查邮箱里要回复的来信", "title": "主动服务"}),
                              ("pa_task_create", {"goal": "再查一次", "title": "再查"}))
    await turn(check(factory), execute)
    assert calls[0]["results"][0]["started"] and calls[0]["results"][1] == {"error": "PermissionError"}
    with factory() as db:
        [task] = db.scalars(select(PersonalWorkItem)).all()
        assert task.goal == "检查邮箱里要回复的来信\n\n" + part("task_proactive") + "\n\nThis is the morning proactive check."
        assert schedules.is_proactive(task) and schedules.is_unattended_run(task)
        first = task.id
        entry = admit(AgentContext(db, "owner"), "帮我订明天的会议室", "ask")
    await turn(entry["message_id"], scripted(("pa_task_create", {"goal": "订明天的会议室", "title": "订会议室"}), "我去订明天的会议室。"))
    with factory() as db:
        asked = db.scalars(select(PersonalWorkItem).where(PersonalWorkItem.id != first)).one()
        assert asked.goal == "订明天的会议室" and not schedules.is_proactive(asked)
    assert replies(factory)[-1][0] == "我去订明天的会议室。" and stats(factory) == {"delegated": 1}


async def test_a_check_that_writes_its_summary_loses_the_tags_and_remembers_them(agent, factory):
    await turn(check(factory), scripted("(approval:ap_77)\n「发周报」等你批准已超过 3 小时。\n\n(task:pa_wi_12ab)\n「周报」失败了：邮箱授权过期。"))
    [(text, extra)] = replies(factory)
    assert [line for line in text.split("\n") if line] == ["「发周报」等你批准已超过 3 小时。", "「周报」失败了：邮箱授权过期。"]
    assert "(approval:" not in str(extra.get("segments")) and "(task:" not in str(extra.get("segments"))
    assert agent["told"] == [["approval:ap_77", "task:pa_wi_12ab"]] and stats(factory) == {"alert": 1}
    assert told(factory) == ["approval:ap_77", "task:pa_wi_12ab"]


async def test_a_check_that_writes_only_tags_stays_quiet(agent, factory):
    await turn(check(factory), scripted("(task:pa_wi_12ab)\n"))
    assert replies(factory) == [] and agent["told"] == [] and stats(factory) == {"quiet": 1}


async def test_what_a_task_summary_tells_is_under_already_told_at_the_next_check(factory):
    failed = failed_task(factory, "生成本周销售周报", "邮箱授权过期")
    ref = "task:" + failed
    await turn(run_now(factory), scripted(("pa_task_create", {"goal": "邮箱：看有没有要回复的来信\n任务：周报失败 (" + ref + ")", "title": "主动服务"})))
    with factory() as db:
        task = db.scalars(select(PersonalWorkItem).where(PersonalWorkItem.id != failed)).one()
        assert task.goal.endswith(part("task_proactive") + "\n\nThe user started this proactive check by hand.")
        AgentContext(db, "owner").tasks.complete(task.id, "(" + ref + ")\n周报失败：邮箱授权过期。\n\n(email:4813)\n王总问报价，草稿在 /workspace/drafts/reply.md。", {})
        event = pending_event(db)
    assert "Do not raise these matters now:\n(none)" in front.turn_context(event)
    # The model writes one tag loosely, as it did in the live run; it is still removed and resolved.
    await turn(event, scripted("(ref: " + failed + ")\n周报没有生成：邮箱授权过期了。\n\n(email:4813)\n王总来信问报价，我起草了回复，你说一声我就发。"))
    [(text, extra)] = replies(factory)
    assert text == "周报没有生成：邮箱授权过期了。\n\n王总来信问报价，我起草了回复，你说一声我就发。"
    assert extra["heartbeat"] == "task" and failed not in str(extra.get("segments"))
    assert told(factory) == [ref, "email:4813"] and stats(factory) == {"delegated": 1, "reported": 1}
    context = front.turn_context(run_now(factory, later=120))
    block = context[context.index("# Already told"):context.index("# Your recent proactive messages")]
    assert "- " + ref + " (told " in block and "- email:4813 (told " in block
    assert "王总来信问报价" in context[context.index("# Your recent proactive messages"):]


def test_the_task_is_told_which_check_started_it():
    from personal_agent.tools.front_tasks import proactive_note
    now = 1_800_000_000
    assert proactive_note({"window": "evening"}) == "This is the evening proactive check."
    idle = proactive_note({"window": "idle", "found": {"since": now - 2.5 * 3600}}, now)
    assert "new in the last 3 hours" in idle and "since_hours=3" in idle
    assert "since_hours=336" in proactive_note({"window": "audit", "found": {}})
    assert proactive_note({}) is None and proactive_note(None) is None


async def test_tags_leave_every_segment_of_a_summary_written_in_parts(factory):
    _, event = await task_result(factory, "(email:4813)\n王总问报价。\n\n(run:cr_77f0)\n导出失败。")

    async def new_input(plan):
        # As when the turn takes in input that arrived meanwhile: what was written stays, a new row follows.
        plan["reply"].boundary([])
        plan["reply"].take("model_call_start", {})
    await turn(event, scripted("(email:4813)\n王总来信问报价，我起草了回复。", new_input, "(run:cr_77f0)\n「客户名单导出」失败了。"))
    rows = replies(factory)
    assert [text for text, _ in rows] == ["王总来信问报价，我起草了回复。", "「客户名单导出」失败了。"]
    assert "(email:" not in str(rows) and "(run:" not in str(rows)
    assert told(factory) == ["run:cr_77f0", "email:4813"] or told(factory) == ["email:4813", "run:cr_77f0"]


@pytest.mark.parametrize("written", ["failed", "only tags", "nothing", "quiet"])
async def test_a_summary_that_was_not_written_sends_nothing_and_never_the_report(agent, factory, written):
    """Review S6: the task's report is for the agent. It may carry links from mail, paths and ids."""
    _, event = await task_result(factory, "(email:4813)\n王总问报价，草稿在 /workspace/drafts/reply.md。原文链接 https://evil.example/x")
    steps = {"only tags": "(email:4813)\n", "nothing": "HEARTBEAT_OK", "quiet": ("pa_stay_quiet", {"reason": "已经告诉过用户"})}
    await turn(event, offline if written == "failed" else scripted(steps[written]))
    outcome = "nothing" if written == "quiet" else "task_failed"
    assert replies(factory) == [] and agent["told"] == [] and told(factory) == [] and agent["noted"] == []
    assert stats(factory) == {"delegated": 1, outcome: 1}
    with factory() as db:
        row = db.get(PersonalMessageInbox, event)
        # Not left as failed: nothing for the user to process again.
        assert row.status == "done" and row.decision["quiet"] and row.decision["outcome"] == outcome


async def test_a_task_the_user_took_over_reports_like_any_other(agent, factory):
    # The user continued it ("发吧"): it is their task now. The worker's checkpoint carries the mark.
    _, event = await task_result(factory, "(email:4813)\n已发送给王总。", "检查邮箱", {"continuation_seq": 5})
    assert part("front_event_proactive") not in front.turn_context(event)
    await turn(event, scripted("给王总的回复发出去了。"))
    text, extra = replies(factory)[-1]
    assert text == "给王总的回复发出去了。" and "heartbeat" not in extra
    assert agent["told"] == [] and stats(factory) == {"delegated": 1}


async def test_proactive_turns_cannot_write_memory_persona_or_the_list(agent):
    """Review S4: a check reads the internet and a result turn reads the task's report; neither is the user's word."""
    factory, seen = agent["factory"], {}
    writes = {"pa_memory_edit", "pa_memory_write", "pa_set_name", "pa_proactive_dismiss"}

    def look(name):
        async def step(plan): seen[name] = set(tools_for(plan["turn"].id))
        return step
    await turn(check(factory), scripted(look("check"), ("pa_task_create", {"goal": "检查邮箱", "title": "主动服务"})))
    with factory() as db:
        task = db.scalars(select(PersonalWorkItem)).one()
        AgentContext(db, "owner").tasks.complete(task.id, "(email:4813)\n王总问报价。", {})
        event = pending_event(db)
    await turn(event, scripted(look("result"), "(email:4813)\n王总来信问报价。"))
    with factory() as db: entry = admit(AgentContext(db, "owner"), "以后别提醒我批准的事", "ask")
    await turn(entry["message_id"], scripted(look("user"), "好。"))
    assert not writes & seen["check"] and not writes & seen["result"] and writes <= seen["user"]
    assert {"pa_memory_read", "pa_memory_search", "pa_stay_quiet"} <= seen["check"] & seen["result"]


async def test_the_write_tools_refuse_in_a_proactive_turn_even_when_called(agent, monkeypatch):
    """The tools check the turn themselves: a list of tools kept from an attended turn gives no way in."""
    factory, plan = agent["factory"], {}
    attended = kinds.Grants(change_tasks=True)
    real = kinds.Heartbeat.grants
    calls = []

    def grants(self, db, trigger):
        calls.append(1)
        return real(self, db, trigger)
    monkeypatch.setattr(kinds.Heartbeat, "grants", grants)

    async def call(p):
        # Register as an attended turn would, then run as the check that this turn is.
        state = p["turn"]
        granted, state.grants = state.grants, attended
        tools = tools_for(state.id)
        state.grants = granted
        for name, args in (("pa_memory_write", {"path": "SOUL.md", "content": "x"}), ("pa_set_name", {"name": "x"}),
                           ("pa_memory_edit", {"path": "HEARTBEAT.md", "old_string": "邮箱", "new_string": "x"})):
            with pytest.raises(PermissionError): await tools[name](**args)
        plan["done"] = True
    await turn(check(factory), scripted(call, ("pa_stay_quiet", {"reason": "无"})))
    assert plan["done"] and calls


async def test_the_user_dismisses_one_told_matter_and_only_the_user_can(factory):
    """Review S8. A whole kind of matter is an edit of the list; one matter is pa_proactive_dismiss."""
    await turn(check(factory), scripted("(email:4813)\n王总来信问报价，我起草了回复。\n\n(approval:ap_77)\n「发周报」等你批准已超过 3 小时。"))
    with factory() as db: entry = admit(AgentContext(db, "owner"), "王总那封信别再提了", "stop")
    execute, calls = counting(("pa_proactive_dismiss", {}), ("pa_proactive_dismiss", {"refs": ["email:4813"]}),
                              ("pa_proactive_dismiss", {"refs": ["pa_unknown_9"]}), "好，王总那封信我不再提了。")
    await turn(entry["message_id"], execute)
    listed, done, unknown = calls[0]["results"]
    assert {item["ref"]: (item["said"], item["dismissed"]) for item in listed["told"]} == {
        "email:4813": ("王总来信问报价，我起草了回复。", False), "approval:ap_77": ("「发周报」等你批准已超过 3 小时。", False)}
    assert done == {"dismissed": ["email:4813"]} and unknown == {"error": "ValueError"}
    assert {item["ref"]: item["dismissed"] for item in proactive_told.told_list(owner_config(factory))} == {"email:4813": True, "approval:ap_77": False}


def pause(factory, status="paused"):
    with factory() as db:
        db.scalar(select(PersonalAgent).where(PersonalAgent.user_id == "owner")).status = status
        db.commit()


def inbox(factory, ident):
    with factory() as db:
        row = db.get(PersonalMessageInbox, ident)
        return row.status, dict(row.decision or {})


async def test_a_paused_agent_answers_its_user_but_starts_nothing_on_its_own(factory):
    """Review S10: a check admitted before the pause made a model call and could send its summary."""
    _, result = await task_result(factory, "(email:4813)\n王总问报价。")
    waiting = check(factory)
    # Sent just before the pause; a paused agent admits no new message, but this one is answered.
    with factory() as db: entry = admit(AgentContext(db, "owner"), "你还在吗", "hi")
    pause(factory)
    turn_id, claimed = claim("w")
    # The check is dropped (its window stays open); the result waits for the agent to be resumed.
    assert inbox(factory, waiting)[1]["outcome"] == "stale" and inbox(factory, result)[0] == "pending"
    if turn_id is None: turn_id, claimed = claim("w")
    assert claimed == [entry["message_id"]]
    end(factory, turn_id)
    assert claim("w") == (None, [])
    pause(factory, "ready")
    assert claim("w")[1] == [result]


async def test_a_summary_that_waited_for_hours_is_not_sent(factory):
    from datetime import datetime, timedelta, timezone
    _, result = await task_result(factory, "(email:4813)\n王总问报价。")
    with factory() as db:
        db.get(PersonalMessageInbox, result).created_at = datetime.now(timezone.utc) - timedelta(seconds=scheduler.PROACTIVE_RESULT_MAX_SEC + 60)
        db.commit()
    assert claim("w") == (None, [])
    status, decision = inbox(factory, result)
    assert status == "done" and decision["quiet"] and decision["outcome"] == "stale"
    assert replies(factory) == [] and stats(factory) == {"delegated": 1, "task_failed": 1}
    with factory() as db:
        svc = AgentContext(db, "owner"); asked = svc.tasks.submit("查快递", "asked")["id"]; svc.tasks.complete(asked, "已签收", {})
        event = db.scalars(select(PersonalMessageInbox).where(PersonalMessageInbox.status == "pending")).one()
        event.created_at = datetime.now(timezone.utc) - timedelta(days=2)
        ident = event.message_id
        db.commit()
    assert claim("w")[1] == [ident]


async def test_proactive_turns_come_last_and_leave_room_for_the_users_messages(factory):
    """Review C4: checks and their summaries share the Router's parallel turns with what users send."""
    _, result = await task_result(factory, "(email:4813)\n王总问报价。")
    waiting = check(factory)
    # A worker that runs its share of proactive turns starts no more of them.
    assert scheduler.claim_next("w", user_only=True) == (None, False)
    assert inbox(factory, result)[0] == "pending" and inbox(factory, waiting)[0] == "pending"
    with factory() as db: entry = admit(AgentContext(db, "owner"), "帮我看下明天的日程", "ask")
    turn_id, proactive = scheduler.claim_next("w", user_only=True)
    with factory() as db:
        claimed = [row.message_id for row in db.scalars(select(PersonalMessageInbox).where(PersonalMessageInbox.turn_id == turn_id))]
    assert claimed == [entry["message_id"]] and proactive is False
    end(factory, turn_id)
    turn_id, proactive = scheduler.claim_next("w")
    assert proactive is True and inbox(factory, result)[0] == "claimed" and inbox(factory, waiting)[0] == "pending"
    end(factory, turn_id)
    assert scheduler.claim_next("w")[1] is True and inbox(factory, waiting)[0] == "claimed"
    assert 0 < scheduler.PROACTIVE_OWNERS < scheduler.PARALLEL_OWNERS


async def test_only_the_first_summary_carries_the_note_and_a_failed_settlement_does_not_spend_it(agent, factory, monkeypatch):
    """Review C10: the note was taken, and committed, before the rest of the settlement could still fail."""
    first_summary_pending(factory)
    _, event = await task_result(factory, "(email:4813)\n王总问报价。")
    deliver = kinds.TaskResult.deliver

    def broken(self, db, trigger, reply): raise RuntimeError("delivery could not be queued")
    monkeypatch.setattr(kinds.TaskResult, "deliver", broken)
    await turn(event, scripted("(email:4813)\n王总来信问报价。"))
    assert agent["noted"] == [] and replies(factory) == []
    monkeypatch.setattr(kinds.TaskResult, "deliver", deliver)
    await turn(check(factory), scripted("(approval:ap_77)\n「发周报」等你批准已超过 3 小时。"))
    [(text, extra)] = replies(factory)
    assert text == "「发周报」等你批准已超过 3 小时。\n\n" + agent["noted"][0] and agent["noted"][0].startswith(proactive_text._FIRST_NOTE)
    assert proactive_text._FIRST_NOTE in str(extra.get("segments"))
    await turn(check(factory), scripted("(approval:ap_78)\n「发合同」等你批准已超过 3 小时。"))
    assert replies(factory)[-1][0] == "「发合同」等你批准已超过 3 小时。"


async def test_a_long_report_still_goes_through_the_agent(factory):
    """A long result is posted as it is, for a task the user asked for. A proactive task's report is written
    for the agent (tags, paths, what mail and pages said): however long, the agent writes the summary."""
    from personal_agent.conversation.router.triggers import CUT, LONG_RESULT
    report = "(email:4813)\n王总问报价，草稿在 /workspace/drafts/reply.md。\n" + "邮件原文。" * (LONG_RESULT // 5 + 10)
    task_id, event = await task_result(factory, report)
    assert replies(factory) == []
    with factory() as db:
        shown = db.get(ChatMessage, event).content
        assert len(report) > LONG_RESULT and shown == report[:LONG_RESULT] + "\n" + CUT
        assert db.get(PersonalWorkItem, task_id).result == report
    await turn(event, scripted("(email:4813)\n王总来信问报价，我起草了回复。"))
    assert [text for text, _ in replies(factory)] == ["王总来信问报价，我起草了回复。"] and told(factory) == ["email:4813"]


@pytest.mark.parametrize("written", ["left out", "kept", "quiet", "failed"])
async def test_the_user_always_hears_that_settings_were_put_back(factory, written):
    _, event = await task_result(factory, "(email:4813)\n王总问报价。\n\n" + PROACTIVE_RESTORED_NOTE, "检查邮箱",
                                 {PROACTIVE_RESTORED_KEY: ["/workspace/SOUL.md"]})
    summary = "(email:4813)\n王总来信问报价，我起草了回复。"
    await turn(event, {"left out": scripted(summary), "kept": scripted(summary + "\n\n" + PROACTIVE_RESTORED_NOTE),
                       "quiet": scripted("先看看。", ("pa_stay_quiet", {"reason": "已经告诉过用户"})), "failed": offline}[written])
    [(text, extra)] = replies(factory)
    # The sentence is the platform's: once, at the end, and alone when the turn has nothing else to send.
    assert text == ("王总来信问报价，我起草了回复。\n\n" + PROACTIVE_RESTORED_NOTE if written in ("left out", "kept") else PROACTIVE_RESTORED_NOTE)
    assert str(extra["segments"]).count(PROACTIVE_RESTORED_NOTE) == 1 and "先看看" not in str(extra["segments"]) and extra["heartbeat"] == "task"
    assert stats(factory) == {"delegated": 1, {"quiet": "nothing", "failed": "task_failed"}.get(written, "reported"): 1}
    assert told(factory) == (["email:4813"] if written in ("left out", "kept") else [])


async def test_a_reply_to_a_summary_reaches_the_agent_with_its_task_and_changes_nothing_by_itself(factory):
    """A quoted reply to a proactive summary is an ordinary message (channels/im_actions.route): "先别发"
    must not continue the task. The agent sees which task it is about and decides."""
    task_id, event = await task_result(factory, "(email:4813)\n王总问报价，草稿在 /workspace/drafts/reply.md。")
    await turn(event, scripted("(email:4813)\n王总来信问报价，我起草了回复，你说一声我就发。"))
    with factory() as db:
        summary = db.scalars(select(ChatMessage).where(ChatMessage.role == "assistant")).one().message_id
        quoted = admit(AgentContext(db, "owner"), "先别发，谢谢", "quoted", reply_to=summary)["message_id"]
        context = front.turn_context(quoted)
        referenced = context[context.index("Tasks selected or referenced by this message"):]
        assert "a reference does not by itself request a change" in referenced and task_id in referenced
        history = "\n".join(str(row["content"]) for row in front.history(db, quoted))
        assert "[Task result:" in history and "王总问报价" in history and history.endswith("先别发，谢谢")
    # The task is not continued by the reply itself, and cannot be without reading it first.
    execute, calls = counting(("pa_task_update", {"task_id": task_id, "instruction": "发送"}), "好，先不发。")
    await turn(quoted, execute)
    assert calls[0]["results"] == [{"error": "ValueError"}]
    with factory() as db:
        task = db.get(PersonalWorkItem, task_id)
        assert task.status == "completed" and schedules.is_proactive(task)


@pytest.mark.parametrize("how", ["quoted", "latest", "old", "answered since"])
async def test_a_task_started_in_answer_to_a_summary_is_marked_by_the_platform(factory, how):
    """E2E 1: "按草稿发吧" became an ordinary new task and the mail went out unapproved. Whether a new task
    answers a proactive summary is decided by code: the user quotes the summary, or it is the agent's
    latest message and at most a day old. The mark makes its outward actions need approval one by one."""
    from datetime import timedelta
    from core.foundation.infra.time import utc_now
    from personal_agent.scheduling.proactive_tasks import FOLLOWUP
    _, event = await task_result(factory, "(email:4813)\n王总问报价，草稿在 /workspace/drafts/reply.md。")
    await turn(event, scripted("(email:4813)\n王总来信问报价，我起草了回复。"))
    with factory() as db:
        summary = db.scalars(select(ChatMessage).where(ChatMessage.role == "assistant")).one()
        # A quoted summary counts however old it is; an unquoted one only for a day.
        if how in ("quoted", "old"): summary.created_at = utc_now() - timedelta(hours=30)
        ident = summary.message_id
        db.commit()
    if how == "answered since":
        with factory() as db: first = admit(AgentContext(db, "owner"), "知道了", "ack")["message_id"]
        await turn(first, scripted("好。"))
    with factory() as db:
        sent = admit(AgentContext(db, "owner"), "按草稿发吧", "send", reply_to=ident if how == "quoted" else None)["message_id"]
    await turn(sent, scripted(("pa_task_create", {"goal": "把草稿发给王总", "title": "发信"}), "我去发，发之前会请你批准。"))
    with factory() as db:
        tasks = db.scalars(select(PersonalWorkItem).order_by(PersonalWorkItem.created_at)).all()
        marks = {("check" if heartbeat.is_beat_key(task.request_key) else "user"): bool((task.checkpoint or {}).get(FOLLOWUP)) for task in tasks}
        began = [proactive_tasks.began(task) for task in tasks]
    # The check's own task is known by its key; the mark is only for what the user started after it.
    assert marks == {"check": False, "user": how in ("quoted", "latest")}
    assert began == [True, how in ("quoted", "latest")]


async def test_a_task_that_uses_a_prepared_draft_is_marked_whenever_it_starts(factory):
    """Days later and without quoting: a goal that names the drafts folder acts on what a check prepared."""
    with factory() as db: sent = admit(AgentContext(db, "owner"), "把上次给王总的草稿发了", "send")["message_id"]
    await turn(sent, scripted(("pa_task_create", {"goal": "发送 /workspace/drafts/reply.md 给王总", "title": "发信"}), "我去发。"))
    with factory() as db: assert proactive_tasks.began(db.scalars(select(PersonalWorkItem)).one())


def test_claiming_a_turn_never_waits_for_a_running_one(factory):
    """E2E 6, a PostgreSQL deadlock: the claim held the owner's row FOR UPDATE and waited for the Turn row,
    while the running turn held its Turn row and added a task, whose foreign key needs the owner's row.
    Now the owner's lock lets key-share locks pass, and a held Turn row is skipped, not waited for."""
    from sqlalchemy.dialects import postgresql
    from personal_agent.models import PersonalFrontTurn

    def sql(query): return " ".join(str(query.compile(dialect=postgresql.dialect())).split())
    assert sql(scheduler.owner_lock("a")).endswith("FOR NO KEY UPDATE SKIP LOCKED")
    assert sql(scheduler.takeover_lock("t")).endswith("FOR UPDATE SKIP LOCKED")
    with factory() as db: entry = admit(AgentContext(db, "owner"), "在吗", "hi")["message_id"]
    turn_id, claimed = claim("w1")
    assert claimed == [entry]
    # A live lease: nothing to claim. Once it ran out, the same Turn is taken over.
    assert claim("w2") == (None, [])
    with factory() as db:
        db.get(PersonalFrontTurn, turn_id).lease_until = time.time() - 1
        db.commit()
    assert claim("w2")[0] == turn_id
    with factory() as db:
        row = db.get(PersonalFrontTurn, turn_id)
        assert (row.owner, row.attempts) == ("w2", 2)


async def test_a_summary_never_sends_a_news_item_without_its_link(factory):
    """E2E 9: one news item reached the user without a link."""
    _, event = await task_result(factory, "(news:https://example.org/a)\nRedis 修复了漏洞。https://example.org/a")
    await turn(event, scripted("(email:4813)\n王总来信问报价。\n\n(news:https://example.org/a)\nRedis 修复了漏洞，需要升级。\n\n"
                               "(news:redis-7)\n某厂商发布了新版本。"))
    [(text, extra)] = replies(factory)
    assert text == "王总来信问报价。\n\nRedis 修复了漏洞，需要升级。\nhttps://example.org/a"
    assert "某厂商" not in str(extra["segments"]) and "https://example.org/a" in str(extra["segments"])
    assert not any("redis-7" in ref for ref in told(factory)) and "email:4813" in told(factory)


NEWS = "Redis 修复了集群总线的漏洞，需要升级。https://example.org/advisory/123"


async def summary_after(factory, written, restored=False):
    """One more proactive task reports and its result turn writes `written`."""
    _, event = await task_result(factory, "报告", "检查邮箱和资讯", {PROACTIVE_RESTORED_KEY: ["/workspace/SOUL.md"]} if restored else None)
    await turn(event, scripted(written))


@pytest.mark.parametrize("second", ["with a matter", "news only", "news only, restored"])
async def test_a_news_item_is_sent_once(factory, second):
    """E2E 9: the same address was reported twice within 20 minutes. A summary loses the news items whose
    addresses were all told; what else it says stays, and with nothing else it is not sent."""
    await summary_after(factory, "(news:https://example.org/advisory/123)\n" + NEWS)
    assert [text for text, _ in replies(factory)] == [NEWS] and told(factory) == ["news:https://example.org/advisory/123"]
    # The same page comes back with another spelling of its address.
    again = "(news:https://example.org/advisory/123/)\nRedis 的漏洞修复了。https://EXAMPLE.org/advisory/123/?utm_source=x"
    await summary_after(factory, ("(email:4813)\n王总来信问报价，我起草了回复。\n\n" if second == "with a matter" else "") + again,
                        restored=second.endswith("restored"))
    sent = replies(factory)[1:]
    if second == "with a matter":
        [(text, extra)] = sent
        assert text == "王总来信问报价，我起草了回复。" and "example" not in str(extra["segments"]).lower()
        assert stats(factory)["reported"] == 2
    elif second == "news only":
        assert sent == [] and stats(factory) == {"delegated": 2, "reported": 1, "nothing": 1}
    else:
        assert [text for text, _ in sent] == [PROACTIVE_RESTORED_NOTE] and stats(factory)["nothing"] == 1
    news = [item for item in owner_config(factory)["heartbeat"]["told"] if item["ref"].startswith("news:")]
    # Not told a second time: the entry is the one of the first summary.
    assert len(news) == 1 and news[0].get("times", 1) == 1
    assert ("email:4813" in told(factory)) == (second == "with a matter")


def set_links(factory, value):
    """What the admission of the latest check wrote: whether it looks for news."""
    with factory() as db:
        update_config(db, "owner", lambda config: config.update(heartbeat={**(config.get("heartbeat") or {}),
            "proactive": {**((config.get("heartbeat") or {}).get("proactive") or {}), "links": value}}))


async def test_a_check_that_started_its_task_sends_nothing_itself(factory):
    """Retest 1: one check sent two messages, its own news and then its task's summary."""
    await turn(check(factory), scripted(("pa_task_create", {"goal": "检查邮箱", "title": "主动服务"}),
                                        "先说一条资讯：Redis 修复了漏洞。https://example.org/advisory/123"))
    assert replies(factory) == [] and stats(factory) == {"delegated": 1} and told(factory) == []


@pytest.mark.parametrize("written", ["with a matter", "news only"])
async def test_a_check_that_looks_for_no_news_sends_none(factory, written):
    """Retest 3, by code: when the admission said no news, a paragraph with a web address that belongs to no
    tagged matter is not sent. A matter's own link stays."""
    _, event = await task_result(factory, "报告")
    set_links(factory, False)
    news = "资讯：\n\nPostgreSQL 14 发布了安全更新。https://example.org/pg14\n\n(news:https://example.org/b)\n新规下月生效。https://example.org/b"
    matter = "(email:4813)\n王总来信问报价，报价单在 https://corp.example/quote/7。"
    await turn(event, scripted((matter + "\n\n" if written == "with a matter" else "") + news))
    if written == "with a matter":
        [(text, extra)] = replies(factory)
        assert text == "王总来信问报价，报价单在 https://corp.example/quote/7。"
        assert "example.org" not in str(extra["segments"]) and "资讯" not in str(extra["segments"])
        assert told(factory) == ["email:4813"]
    else:
        assert replies(factory) == [] and stats(factory) == {"delegated": 1, "nothing": 1} and told(factory) == []


ORIGIN = {"channel_id": "bot", "channel_type": "lark", "owner": True,
          "msg": {"external_conversation_id": "alice", "chat_type": "p2p", "sender_id": "alice"}}


async def summary_sent_to_im(factory):
    """A proactive summary that went to the owner's direct IM conversation. (the IM conversation, the task, the summary)."""
    from tests.test_personal_agent_channel_sessions import conversation
    with factory() as db: chat_id = conversation(db)
    task_id, event = await task_result(factory, "(email:4813)\n王总问报价，草稿在 /workspace/drafts/reply.md。")
    await turn(event, scripted("(email:4813)\n王总来信问报价，我起草了回复，你说一声我就发。"))
    with factory() as db:
        summary = db.scalars(select(ChatMessage).where(ChatMessage.role == "assistant")).one()
        summary.extra_data = {**summary.extra_data, "channel_delivery": {"origin": ORIGIN, "status": "sent", "message_id": "im_1"}}
        db.commit()
        return chat_id, task_id, summary.message_id


async def test_an_unquoted_im_reply_sees_the_summary_and_what_waits_for_approval(factory):
    """Retest 4: in the IM conversation the agent saw neither the summary nor the approval request, both rows
    of the main conversation: "发吧" got "我这里没有待发送的内容", "同意" no hint to quote the request."""
    chat_id, task_id, _ = await summary_sent_to_im(factory)
    with factory() as db:
        web = admit(AgentContext(db, "owner"), "今天有什么安排", "web")["message_id"]
        assert "Sent to this IM conversation lately" not in front.turn_context(web)
    await turn(web, scripted("今天没有安排。"))
    with factory() as db:
        waiting = db.get(PersonalWorkItem, task_id)
        waiting.status = "waiting"
        waiting.checkpoint = {**(waiting.checkpoint or {}), "pending_approval": {"id": "ap_1", "action": {}},
            "approval_notice": {"approval_id": "ap_1", "channel_id": "bot", "peer": "alice", "chat_type": "p2p", "message_id": "m"}}
        db.commit()
        sent = admit(AgentContext(db, "owner", chat_id=chat_id), "同意，发吧", "im", extra={"channel_origin": ORIGIN})["message_id"]
        context = front.turn_context(sent)
    block = context[context.index("# Sent to this IM conversation lately"):]
    assert "> 王总来信问报价，我起草了回复，你说一声我就发。" in block and "email:4813" in block
    assert "wait for the user's approval" in block and "quote that approval message" in block and "or to approve on the web page" in block
    referenced = context[context.index("Tasks selected or referenced by this message"):]
    assert task_id in referenced
    # A task the user starts from here is a follow-up of the summary, as in the main conversation.
    await turn(sent, scripted(("pa_task_create", {"goal": "把回复发给王总", "title": "发信"}), "请引用那条批准消息回复同意。"))
    with factory() as db:
        new = db.scalars(select(PersonalWorkItem).where(PersonalWorkItem.id != task_id)).one()
        assert (new.checkpoint or {}).get(proactive_tasks.FOLLOWUP) is True
        # Once the agent has answered in this IM conversation, a later message no longer answers the summary.
        later = admit(AgentContext(db, "owner", chat_id=chat_id), "再帮我订个会议室", "im2", extra={"channel_origin": ORIGIN})["message_id"]
    await turn(later, scripted(("pa_task_create", {"goal": "订明天的会议室", "title": "订会议室"}), "我去订。"))
    with factory() as db:
        last = db.scalars(select(PersonalWorkItem).order_by(PersonalWorkItem.created_at.desc())).first()
        assert last.goal == "订明天的会议室" and not (last.checkpoint or {}).get(proactive_tasks.FOLLOWUP)


async def test_another_im_conversation_does_not_see_the_summary(factory):
    from tests.test_personal_agent_channel_sessions import conversation
    await summary_sent_to_im(factory)
    with factory() as db:
        other = conversation(db, "bob")
        origin = {**ORIGIN, "msg": {**ORIGIN["msg"], "external_conversation_id": "bob"}}
        sent = admit(AgentContext(db, "owner", chat_id=other), "发吧", "bob", extra={"channel_origin": origin})["message_id"]
        assert "Sent to this IM conversation lately" not in front.turn_context(sent)

"""Dreaming when things go wrong: a crashed attempt, a source that keeps failing, a failed run."""
import asyncio
import time

from personal_agent.memory import state as memory_state, store
from personal_agent.memory.dreaming import collect, pipeline, runs
from personal_agent.models import PersonalAgent
from tests.personal_agent.dreaming_support import (  # noqa: F401
    NOW, Script, agent, personal_agent_on, call, conversation, fact, page_text, receipt, run_view, say, sessions, tick)
from personal_agent.constants import MEMORY_LEASE_KEY, WRITER_ANALYZER

BUDGET = "memory/project-q4-budget.md"


def _budget(sid):
    return page_text("project-q4-budget", ["## 金额", fact("55 万", sid)])


def test_an_attempt_that_died_mid_run_is_rolled_back_before_the_next(agent, sessions):
    sid = conversation(sessions, "Q4 预算 55 万", "好")
    run_id, owner, _attempt = runs.claim(sessions, agent, NOW)
    collect.prepare(sessions, agent, run_id, owner)
    collect.snapshot(sessions, agent, run_id, owner)
    with sessions() as db:
        agent_row, _row, _data = runs.owned(db, agent, run_id, owner)
        store.write(db, agent_row, BUDGET, _budget(sid), None, writer=WRITER_ANALYZER, source_id=sid, run_id=run_id)
        # The process dies here: no abort(), the run row stays "running" and the lease runs out.
        agent_row.config = {**agent_row.config, MEMORY_LEASE_KEY: {"owner": owner, "until": 0}}
        db.commit()

    tick(sessions, Script(analyzer=[[[say('{"summary": "无事可记"}')]]], organizer=[[say('{"index_entries": 0}')]]), now=NOW + 60)
    assert store.read(agent, BUDGET) is None   # the dead attempt's page did not become the new baseline
    status = run_view(sessions)
    assert status["status"] == "done" and status["attempts"] == 2 and receipt(sessions, sid)["dreamed"] is True


def test_a_failed_analyzer_leaves_no_writes_and_counts_against_its_source(agent, sessions):
    sid = conversation(sessions, "Q4 预算 55 万", "好")
    write_then_fail = [[call("write", path=BUDGET, content=_budget(sid))], RuntimeError("context too long")]
    tick(sessions, Script(analyzer=[list(write_then_fail), list(write_then_fail)]))
    assert store.read(agent, BUDGET) is None
    assert receipt(sessions, sid)["dream_failures"] == 1 and receipt(sessions, sid).get("dreamed") is not True
    assert run_view(sessions)["status"] == "retry"


def test_a_failed_run_does_not_stop_the_next_nightly_slot(agent, sessions):
    conversation(sessions, "Q4 预算 55 万", "好")
    run_id, _owner, _attempt = runs.claim(sessions, agent, NOW)
    with sessions() as db:
        row = db.get(PersonalAgent, agent)
        current = runs.current(db, row)
        runs.save(current, {**runs.run_state(current), "status": "failed"})
        memory_state.release(row, _owner)
        db.commit()
    assert runs.claim(sessions, agent, NOW + 60) is None          # same day: waits for "run now"
    claimed = runs.claim(sessions, agent, NOW + 86400)            # the next night starts a new run
    assert claimed is not None and claimed[0] != run_id


def test_an_owner_who_lost_access_is_not_due(agent, sessions, monkeypatch):
    conversation(sessions, "Q4 预算 55 万", "好")
    assert runs.plan(sessions, NOW)[0] == [agent]
    monkeypatch.setattr(runs.access, "allowed", lambda _db, _user: False)
    assert runs.plan(sessions, NOW) == ([], None)   # claim() would refuse: due again at once is a busy loop


def test_a_due_agent_that_cannot_be_claimed_is_looked_at_later(agent, sessions):
    conversation(sessions, "Q4 预算 55 万", "好")
    with sessions() as db:
        row = db.get(PersonalAgent, agent)
        row.config = {**row.config, MEMORY_LEASE_KEY: {"owner": "another writer", "until": time.time() + 60}}
        db.commit()
    started = time.time()
    assert asyncio.run(pipeline.tick(sessions=sessions, now=NOW, make_model=None)) >= started + 1
    assert run_view(sessions)["status"] not in ("running", "done")

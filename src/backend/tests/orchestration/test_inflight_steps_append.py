"""The in-flight array columns are patched with what changed, and always read as a whole write.

A write sends only the steps recorded since the last one (the database keeps the stored steps and
replaces the unknown-outcome results that closed calls since answered) and only the tool cards
from the first one that changed. Whatever mix of tool cycles, parallel calls, context steps,
sub-agent steps, rewritten answers, late results, failed writes and steers a turn goes through,
``model_steps`` must equal ``canonical_steps`` of the turn's record and ``tool_calls`` /
``tool_calls_display`` the stored forms of its cards after every write — the same values a whole
rewrite would have stored.

``drive_scenario`` is also run against PostgreSQL (jsonb operators) by the work package's
dialect check; here it runs on SQLite (JSON1 functions).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import core.chat.runtime.chunks as chunks
import core.chat.runtime.inflight_draft as inflight_draft
import core.chat.runtime.snapshots as snapshots
from core.chat.constants import IN_FLIGHT_KEY
from core.chat.runtime.turn_state import TurnState
from core.chat.tool_log import SegmentRecorder
from core.db.models import ChatMessage, ChatRun, ChatSession
from core.db.history_projection import tool_call_for_history
from core.llm.runtime.model_steps import GrowingRecord, canonical_steps
from tests.db_support import file_engine, session_factory, share_factory


class _Offsets:
    def __init__(self):
        self.last = 0

    async def prove_ownership(self):
        return None


def _assistant(*call_ids, text=""):
    blocks = [{"type": "text", "text": text}] if text else []
    blocks += [{"type": "tool_call", "id": cid, "name": f"tool-{cid}", "input": "{}"} for cid in call_ids]
    return {"type": "model_step", "step": {"schema": "harness.steps.v1", "kind": "assistant", "blocks": blocks}}


def _result(*call_ids):
    blocks = [
        {"type": "tool_result", "id": cid, "name": f"tool-{cid}", "output": f"out {cid} \u4e2d" * 50, "state": "success"}
        for cid in call_ids
    ]
    return {"type": "model_step", "step": {"schema": "harness.steps.v1", "kind": "tool_result", "blocks": blocks}}


def _call(cid):
    return {"type": "tool_call", "tool_name": f"tool-{cid}", "tool_args": {"q": cid}, "tool_id": cid}


def _settle(cid):
    return {"type": "tool_result", "tool_name": f"tool-{cid}", "result": {"hits": "\u4e2d" * 3000}, "tool_id": cid}


def _context(text):
    return {
        "type": "model_step",
        "step": {"schema": "harness.steps.v1", "kind": "context", "blocks": [{"type": "text", "text": text}]},
    }


def _seed(sessions, message_ids):
    with sessions() as db:
        db.add(ChatSession(chat_id="c", user_id="u", title="t"))
        db.add(ChatRun(run_id="r", chat_id="c", user_id="u", message_id=message_ids[0], status="running", lease_owner="o"))
        for message_id in message_ids:
            db.add(ChatMessage(message_id=message_id, chat_id="c", role="assistant", content=""))
        db.commit()


def _turn() -> TurnState:
    turn = TurnState(chat_id="c", context={}, message_id="m1", model_name="x", run_id="r", user_id="u")
    turn.owner = "o"
    turn.current_message_id = "m1"
    turn.segments = SegmentRecorder()
    turn.offsets = _Offsets()
    turn.journal = SimpleNamespace(append_operation=lambda *_args, **_kwargs: None)

    async def emit(event, terminal=False):
        turn.offsets.last += 1

    turn.emit = emit
    return turn


async def drive_scenario(sessions, monkeypatch) -> list:
    """Run a turn through every kind of step change; check the column after each write.

    Returns the writes, for callers that check what they carried.
    """
    _seed(sessions, ["m1", "m2"])
    writes, fail_next = [], []
    real_write = inflight_draft.write_row

    def write_row(run_id, owner, write):
        writes.append(write)
        if fail_next:
            fail_next.pop()
            raise RuntimeError("db down")
        return real_write(run_id, owner, write)

    monkeypatch.setattr(inflight_draft, "write_row", write_row)
    turn = _turn()

    async def step(*chunk_list):
        for chunk in chunk_list:
            async with turn.state_lock:
                await chunks.consume_chunk(turn, chunk)
        await snapshots._flush_pending(turn)
        with sessions() as db:
            row = db.get(ChatMessage, turn.current_message_id)
            stored = (
                row.extra_data["segments"],
                row.content,
                row.thinking,
                row.model_steps,
                row.tool_calls,
                row.tool_calls_display,
            )
            marker = row.extra_data[IN_FLIGHT_KEY]
        cards = [inflight_draft._card_forms(card)[0] for card in turn.tool_calls_log]
        assert marker["run_id"] == "r" and marker["event_offset"] <= turn.offsets.last
        assert stored == (
            turn.segments.snapshot() or None,
            turn.full_response,
            [block for block in turn.thinking_log if block.get("content")] or None,
            canonical_steps(turn.model_steps) or None,
            cards or None,
            [tool_call_for_history(card) for card in cards] or None,
        )

    # Two parallel calls, answered one by one.
    await step(
        {"type": "thinking", "delta": "think "},
        {"type": "thinking", "delta": "more"},
        {"type": "content", "delta": "plan. "},
        _call("c1"),
        _call("c2"),
        _assistant("c1", "c2", text="plan. "),
    )
    await step(_result("c1"), _settle("c1"))
    await step(_result("c2"), {"type": "thinking", "delta": "round two"})
    await step({"type": "thinking", "delta": " grows"})
    await step({"type": "content", "delta": "answer "}, {"type": "thinking", "delta": " late"})
    await step({"type": "content", "delta": "continues"})
    await step(_settle("c2"), {"type": "model_dispatch"})
    # A sub-agent's steps land on its (still running) card; progress that changes nothing.
    await step(_call("c9"), _assistant("c9"))
    await step(
        {"type": "subagent_event", "parent_tool_id": "c9", "sub_type": "thinking", "delta": "hmm", "agent_name": "a"},
        {"type": "subagent_event", "parent_tool_id": "c9", "sub_type": "job_progress", "done": 1},
    )
    await step(_result("c9"), _settle("c9"))
    # A hook's context step, then a call whose result arrives later.
    await step(_context("reminder"))
    await step(_assistant("c3"))
    await step(_result("c3"))
    # The answer is rewritten after the fact: the record is replaced.
    await step({"type": "content_replace", "content": "rewritten"})
    await step(_assistant("c4"))
    # A response before c4 is answered, then c4's late result: not a plain continuation.
    await step(_assistant("c5"))
    await step(_result("c4"), _result("c5"))
    await step(_assistant("c6"))
    await step(_result("c6"))
    # A write that does not land: the next one carries the whole record.
    fail_next.append(True)
    await step(_assistant("c7"))
    await step(_result("c7"))
    # A steer moves the turn to its next message.
    async with turn.state_lock:
        turn.current_message_id = "m2"
        turn.model_steps = []
        turn.tool_calls_log = []
    await step(_assistant("c8"))
    await step(_result("c8"))
    return writes


@pytest.mark.asyncio
async def test_the_stored_record_is_canonical_after_every_append(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / "steps.sqlite")
    sessions = session_factory(engine)
    share_factory(monkeypatch, sessions)
    try:
        writes = await drive_scenario(sessions, monkeypatch)
    finally:
        engine.dispose()
    appends = [w for w in writes if w.steps_keep is not None]
    # Writes after the first send what changed since the last one, not the record so far.
    assert appends and all(len(w.model_steps) < len(w.stored_steps) for w in appends)
    patches = [w for w in writes if w.cards_keep is not None]
    # Cards: only the ones from the first that changed.
    assert patches and all(len(w.tool_calls) < w.cards_keep + len(w.tool_calls) for w in patches)


@pytest.mark.asyncio
async def test_a_barrier_sends_one_step_however_long_the_turn(monkeypatch):
    writes = []
    monkeypatch.setattr(inflight_draft, "write_row", lambda run_id, owner, write: writes.append(write) or True)
    turn = _turn()
    for index in range(30):
        cid = f"c{index}"
        await chunks.consume_chunk(turn, {"type": "tool_call", "tool_name": "s", "tool_args": {}, "tool_id": cid})
        await chunks.consume_chunk(turn, _assistant(cid))
        await chunks.consume_chunk(turn, _result(cid))
        await chunks.consume_chunk(turn, {"type": "tool_result", "tool_name": "s", "result": "x", "tool_id": cid})
    step_writes = [w for w in writes if "steps" in w.groups]
    # The first write of the record is whole (its canonical form: the opening response and the
    # unknown-outcome result that closes its call); every later one keeps every step already
    # stored and carries the new step — with, for a response that opens a call, the
    # unknown-outcome result that closes it until its own result replaces that.
    assert [len(w.model_steps) for w in step_writes] == [2, 1] * 30
    assert [w.steps_keep for w in step_writes] == [None, *range(1, 60)]
    # A card write carries only the cards that changed: the one the response opens, and the
    # previous one, settled since. The cards before them stay in the column.
    card_writes = [w for w in writes if "cards" in w.groups]
    assert [(w.cards_keep, len(w.tool_calls)) for w in card_writes] == [(None, 1), (None, 2)] + [
        (keep, 2) for keep in range(1, 29)
    ]


@pytest.mark.asyncio
async def test_a_touch_that_changes_no_card_writes_nothing(monkeypatch):
    writes = []
    monkeypatch.setattr(inflight_draft, "write_row", lambda run_id, owner, write: writes.append(write) or True)
    turn = _turn()
    await chunks.consume_chunk(turn, _call("c1"))
    await chunks.consume_chunk(turn, _assistant("c1"))
    before = len(writes)
    for _ in range(5):
        # Batch-job progress lives only in the live stream; it leaves the card as it was.
        await chunks.consume_chunk(
            turn, {"type": "subagent_event", "parent_tool_id": "c1", "sub_type": "job_progress", "done": 1}
        )
        await snapshots._flush_pending(turn)
    assert len(writes) == before and not turn.draft.dirty


@pytest.mark.asyncio
async def test_a_sub_step_that_changes_nothing_does_not_touch_the_card(monkeypatch):
    monkeypatch.setattr(inflight_draft, "write_row", lambda run_id, owner, write: True)
    turn = _turn()
    await chunks.consume_chunk(turn, _call("c1"))
    touched = []
    monkeypatch.setattr(turn.draft, "touch_card", touched.append)

    def sub(**fields):
        return {"type": "subagent_event", "parent_tool_id": "c1", **fields}

    await chunks.consume_chunk(turn, sub(sub_type="thinking", delta="hmm", agent_name="a"))
    assert touched == ["c1"]
    await chunks.consume_chunk(turn, sub(sub_type="job_progress", done=1))
    await chunks.consume_chunk(turn, sub(sub_type="thinking", delta=""))
    await chunks.consume_chunk(turn, sub(sub_type="content", delta="answer", agent_name="a"))
    await chunks.consume_chunk(turn, sub(sub_type="thinking", delta="x", parent_tool_id="nobody"))
    assert touched == ["c1"]


def _random_record_growth(rng):
    """A record growing step by step: answered, late, missing, orphan and reused ids, context
    steps, and now and then a rewrite that replaces the list (and so every step)."""
    record, open_ids, made = [], [], 0
    for _ in range(rng.randint(1, 40)):
        roll = rng.random()
        if roll < 0.35:
            calls = [f"c{made + n}" for n in range(rng.randint(0, 3))]
            made += len(calls)
            if rng.random() < 0.05 and made:
                calls.append(f"c{rng.randrange(made)}")  # A reused call id.
            open_ids.extend(calls)
            record.append(_assistant(*calls, text=f"t{len(record)}")["step"])
        elif roll < 0.7 and open_ids:
            answered = [open_ids.pop(rng.randrange(len(open_ids))) for _ in range(rng.randint(1, len(open_ids)))]
            record.append(_result(*answered)["step"])
        elif roll < 0.78:
            record.append(_result(f"orphan{len(record)}")["step"])
        elif roll < 0.86 and made:
            record.append(_result(f"c{rng.randrange(made)}")["step"])  # A duplicate or early result.
        elif roll < 0.94:
            record.append({"schema": "harness.steps.v1", "kind": "context", "blocks": [{"type": "text", "text": "ctx"}]})
        else:
            record = [dict(step) for step in record]  # A rewrite: same values, new steps.
        yield record


@pytest.mark.parametrize("seed", range(300))
def test_incremental_canonical_record_equals_a_whole_rebuild(seed):
    import random

    canonical = GrowingRecord()
    for record in _random_record_growth(random.Random(seed)):
        assert canonical.of(list(record)) == canonical_steps(record)


@pytest.mark.parametrize("seed", range(300))
def test_incremental_markdown_check_equals_a_whole_check(seed):
    import random

    from core.chat.message_parser import looks_markdown

    rng = random.Random(seed)
    markdown, text = inflight_draft._Markdown(), ""
    for _ in range(30):
        piece = "".join(rng.choice("ab #*`\n\t") for _ in range(rng.randint(0, 4)))
        text = piece if rng.random() < 0.1 else text + piece
        assert markdown.of(text) == looks_markdown(text), repr(text)

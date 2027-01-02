"""State machine of the pending design_pick choice."""

import asyncio

import pytest
from core.agent.interaction import confirmation as mc
from core.workspace.sandbox.constants import (
    DECISION_ALLOW,
    DECISION_ALLOW_SESSION,
    DECISION_CHOICE,
    DECISION_SKIP,
    KIND_DESIGN_PICK,
    KIND_MYSPACE,
    OP_WRITE,
    STATUS_BLOCKED,
)

_OPTIONS = [
    {"id": "a", "title": "深色科技风", "image_file_id": "fid_a", "brief": ""},
    {"id": "b", "title": "明亮商务风", "image_file_id": "fid_b", "brief": ""},
    {"id": "c", "title": "极简卡片风", "image_file_id": "fid_c", "brief": ""},
]


@pytest.fixture(autouse=True)
def _in_process_store(monkeypatch):
    """The state machine is under test, not a Redis server."""
    monkeypatch.setattr("core.foundation.infra.ephemeral.redis_configured", lambda: False)


def _drain(chat_id: str) -> list:
    q = mc.get_ui_queue(chat_id)
    out = []
    while q is not None and not q.empty():
        out.append(q.get_nowait())
    return out


def _pick(chat_id: str, question: str = "选哪个？", interactive: bool = True):
    return mc.pick(chat_id=chat_id, question=question, options=_OPTIONS, interactive=interactive)


def _gate(chat_id: str):
    return mc.gate(chat_id=chat_id, op=OP_WRITE, logical_path="/myspace/x.txt", interactive=True)


async def _pending(waiting) -> asyncio.Task:
    """Start a confirmation and let it register."""
    task = asyncio.create_task(waiting)
    await asyncio.sleep(0.05)
    return task


async def _finish(task):
    return await asyncio.wait_for(task, timeout=2)


async def test_pick_rejects_invalid_decisions_then_takes_a_choice():
    chat_id = "chat_dp_chosen"
    task = await _pending(_pick(chat_id))
    (info,) = _drain(chat_id)
    assert info["kind"] == KIND_DESIGN_PICK and info["question"] == "选哪个？"
    assert [o["id"] for o in info["options"]] == ["a", "b", "c"]

    async def decide(decision, **choice):
        return await mc.set_decision_shared(chat_id, info["confirm_id"], decision, **choice)

    assert (await decide(DECISION_CHOICE, option_id="zzz"))["reason"] == "bad_option"
    assert (await decide(DECISION_CHOICE))["reason"] == "bad_option"
    # A write authorization is not an answer to a design question.
    assert (await decide(DECISION_ALLOW))["reason"] == "bad_decision"
    assert (await decide(DECISION_CHOICE, option_id="b"))["ok"] is True
    assert await _finish(task) == {"status": "chosen", "option_id": "b"}


async def test_pick_skip():
    chat_id = "chat_dp_skip"
    task = await _pending(_pick(chat_id))
    (info,) = _drain(chat_id)
    assert (await mc.set_decision_shared(chat_id, info["confirm_id"], DECISION_SKIP))["ok"] is True
    assert await _finish(task) == {"status": "skipped"}


async def test_pick_non_interactive_blocked():
    out = await _pick("chat_dp_ni", interactive=False)
    assert out["status"] == STATUS_BLOCKED


async def test_concurrent_second_question_rejected():
    """When the same chat already has a pending picker, another question's pick is rejected outright (no concurrent cards)."""
    chat_id = "chat_dp_conc"
    first = await _pending(_pick(chat_id, "问题一？"))
    out2 = await _pick(chat_id, "问题二？")
    assert out2["status"] == "already_pending"
    # the first one is unaffected and can still be selected normally
    info = (await mc.get_all_pending_shared(chat_id))[0]
    await mc.set_decision_shared(chat_id, info["confirm_id"], DECISION_CHOICE, option_id="a")
    assert (await _finish(first))["status"] == "chosen"


@pytest.mark.parametrize("start", [_pick, _gate])
async def test_cancel_cleans_pending_and_signals_expire(start):
    """A cancelled run must clear the pending registration and push an expire signal to retract the card."""
    chat_id = f"chat_cancel{start.__name__}"
    task = await _pending(start(chat_id))
    _drain(chat_id)  # consume the card-popup signal
    assert len(await mc.get_all_pending_shared(chat_id)) == 1

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await mc.get_all_pending_shared(chat_id) == []
    assert any(s.get("expired") for s in _drain(chat_id))


async def test_allow_session_cascade_skips_design_pick():
    """When a myspace write-confirm chooses "allow for this whole session", a design_pick pending in the same chat must not be woken by the cascade."""
    chat_id = "chat_dp_cascade"
    pick_task = await _pending(_pick(chat_id))
    gate_task = await _pending(_gate(chat_id))
    signals = _drain(chat_id)
    gate_cid = next(s["confirm_id"] for s in signals if s.get("kind") == KIND_MYSPACE)

    res = await mc.set_decision_shared(chat_id, gate_cid, DECISION_ALLOW_SESSION)
    assert res["ok"] is True
    assert res["cascaded"] == []  # design_pick not cascaded
    assert (await _finish(gate_task)) is None  # write allowed through

    # design_pick is still pending; a normal selection can complete it
    assert not pick_task.done()
    pendings = await mc.get_all_pending_shared(chat_id)
    assert len(pendings) == 1 and pendings[0]["kind"] == KIND_DESIGN_PICK
    res = await mc.set_decision_shared(
        chat_id, pendings[0]["confirm_id"], DECISION_CHOICE, option_id="c"
    )
    assert res["ok"] is True
    assert await _finish(pick_task) == {"status": "chosen", "option_id": "c"}

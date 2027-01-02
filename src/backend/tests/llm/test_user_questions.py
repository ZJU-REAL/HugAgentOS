"""Public state-machine tests for suspended user questions."""

import asyncio

import pytest
from core.agent.interaction import user_questions as uq
from tests.llm.conftest import running

pytestmark = pytest.mark.usefixtures("local_interactions")

_CHAT = "chat_user_question"
_QUESTIONS = [
    {
        "id": "style",
        "header": "页面风格",
        "question": "你希望采用哪种视觉方向？",
        "options": [{"label": "政务简洁 (Recommended)"}, {"label": "现代视觉"}],
        "multi_select": False,
    },
]


def _drain() -> list[dict]:
    queue, items = uq.get_ui_queue(_CHAT), []
    while queue is not None and not queue.empty():
        items.append(queue.get_nowait())
    return items


def _ask(**kwargs):
    return uq.ask(chat_id=_CHAT, questions=_QUESTIONS, **{"interactive": True, **kwargs})


async def test_answer_resumes_same_wait_and_emits_authoritative_resolution():
    async with running(_ask(timeout=2)) as [waiting]:
        await asyncio.sleep(0)
        [request] = _drain()
        assert request["event"] == "requested" and uq.has_pending(_CHAT) is True
        option = request["questions"][0]["options"][0]
        assert option["recommended"] is True and option["id"] == "option_1"
        rid = request["request_id"]

        invalid = await uq.answer_shared(
            _CHAT, rid, [{"id": "style", "selected": ["not-an-option"]}]
        )
        assert invalid["ok"] is False and invalid["reason"] == "bad_answer"
        assert uq.has_pending(_CHAT) is True and not waiting.done()

        answer = {"id": "style", "selected": ["option_1"], "custom": "整体偏蓝色"}
        assert await uq.answer_shared(_CHAT, rid, [answer]) == {"ok": True, "outcome": "answered"}
        result = await asyncio.wait_for(waiting, timeout=1)
    expected = {"selected": [], "selected_labels": [], "custom": "整体偏蓝色", "skipped": False}
    assert result == {"status": "answered", "answers": [{"id": "style", **expected}]}
    assert uq.has_pending(_CHAT) is False
    assert _drain() == [{"event": "resolved", "request_id": rid, "outcome": "answered"}]


async def test_skip_and_timeout_have_distinct_results_and_clean_pending_state():
    async with running(_ask(timeout=2)) as [skipped]:
        await asyncio.sleep(0)
        skip = [{"id": "style", "selected": [], "skipped": True}]
        assert (await uq.answer_shared(_CHAT, _drain()[0]["request_id"], skip))["ok"] is True
        result = await skipped
    assert result["status"] == "answered" and result["answers"][0]["skipped"] is True

    assert await _ask(timeout=0.01) == {"status": "timeout", "answers": []}
    assert uq.has_pending(_CHAT) is False and _drain()[-1]["outcome"] == "timeout"


async def test_non_interactive_question_does_not_register_a_wait():
    assert await _ask(interactive=False) == {"status": "blocked_non_interactive", "answers": []}
    assert await uq.get_all_pending_shared(_CHAT) == []


async def test_answer_claim_at_timeout_boundary_remains_authoritative():
    """An accepted answer stays authoritative when consumed after its deadline."""
    async with running(_ask(timeout=0.1)) as [waiting]:
        await asyncio.sleep(0.01)
        rid = (await uq.get_all_pending_shared(_CHAT))[0]["request_id"]
        answer = [{"id": "style", "selected": ["option_1"]}]
        assert (await uq.answer_shared(_CHAT, rid, answer))["ok"] is True
        await asyncio.sleep(0.12)
        result = await waiting
    assert result["status"] == "answered" and result["answers"][0]["selected"] == ["option_1"]


def test_question_contract():
    for bad, message in ((_QUESTIONS * 2, "问题 id 重复"), ([], "至少")):
        with pytest.raises(uq.UserQuestionValidationError, match=message):
            uq.normalize_questions(bad)
    options = [{"label": f"选项 {choice}"} for choice in range(5)]
    batch = [{"id": f"q-{i}", "question": "请选择", "options": options} for i in range(4)]
    normalized = uq.normalize_questions(batch)
    assert len(normalized) == 4
    first = normalized[0]["options"][0]
    assert (first["id"], first["label"]) == ("option_1", "选项 0")

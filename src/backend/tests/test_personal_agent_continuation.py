"""Owner-facing continuation of an existing task after its execution ends."""
import pytest
from personal_agent.context import AgentContext
from personal_agent.conversation.message_routing import admit
from personal_agent.tasks.task_threads import history
from personal_agent.conversation.associations import instructions
from personal_agent.models import PersonalWorkItem
from personal_agent.worker import inputs
from tests.test_personal_agent_routing import sessions, personal_agent_on, scripted, turn  # noqa: F401


def test_completed_task_accepts_followup_in_same_conversation_once(sessions):
    with sessions() as db:
        svc = AgentContext(db, "owner")
        task = svc.tasks.submit("Write a report", "initial")
        svc.tasks.complete(task["id"], "Original report", {})
        before = history(svc, task["id"])
        result = admit(svc, "Add a conclusion", "followup", work_item_ids=[task["id"]], intent="update")
        assert result == admit(svc, "Add a conclusion", "followup", work_item_ids=[task["id"]], intent="update")
        [updated] = svc.tasks.list()
        assert updated["id"] == task["id"] and updated["status"] == "queued"
        assert updated["result"] == "Original report"
        after = history(svc, task["id"])
        # The same Worker session resumes; the follow-up is its next input, delivered once.
        assert after["chat_id"] == before["chat_id"]
        assert [text for _, text in inputs.unread(db, db.get(PersonalWorkItem, task["id"]))] == ["Add a conclusion"]


async def test_implicit_followup_requires_inspecting_target_before_changing_it(sessions):
    with sessions() as db:
        svc = AgentContext(db, "owner")
        task = svc.tasks.submit("Write report", "initial")
        entry = admit(svc, "Add a conclusion", "followup")
    await turn(entry["message_id"], scripted(("pa_task_update", {"task_id": task["id"], "instruction": "Add a conclusion"}), "Checking the report first."))
    with sessions() as db:
        assert instructions(db, task.get("chat_id"), task["id"]) == []
        entry = admit(AgentContext(db, "owner"), "Please continue that report", "followup-2")
    await turn(entry["message_id"], scripted(("pa_task_get", {"task_id": task["id"]}), ("pa_task_update", {"task_id": task["id"], "instruction": "Add a conclusion"}), "Continuing the report."))
    with sessions() as db:
        assert instructions(db, task.get("chat_id"), task["id"]) == ["Add a conclusion"]


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_ended_task_continuation_clears_old_execution_state(sessions, status):
    with sessions() as db:
        svc = AgentContext(db, "owner")
        task = svc.tasks.submit("Read a document", "initial")
        row = db.get(PersonalWorkItem, task["id"])
        row.status = status
        row.checkpoint = {"approved_scopes": ["computer:cloud"], "approved_action_payloads": {"a": {}}, "auto_resumes": 2,
                          "task_wait_reason": "old error", "action_receipts": {"a": {"status": "done"}}}
        db.commit()
        admit(svc, "Try the next page", "followup", work_item_ids=[task["id"]], intent="update")
        [updated] = svc.tasks.list()
        assert updated["status"] == "queued"
        assert not row.checkpoint.get("approved_scopes") and not row.checkpoint.get("approved_action_payloads")
        assert row.checkpoint["action_receipts"]["a"]["status"] == "done"


def test_unknown_external_effect_stays_blocked_after_followup(sessions):
    with sessions() as db:
        svc = AgentContext(db, "owner")
        task = svc.tasks.submit("Send an email", "initial")
        row = db.get(PersonalWorkItem, task["id"])
        row.status = "failed"
        row.checkpoint = {"action_receipts": {"mail": {"status": "uncertain"}}}
        db.commit()
        admit(svc, "Continue", "followup", work_item_ids=[task["id"]], intent="update")
        [updated] = svc.tasks.list()
        assert updated["status"] == "waiting" and updated["uncertain_actions"] == ["mail"]
        with pytest.raises(ValueError): svc.tasks.retry(task["id"])

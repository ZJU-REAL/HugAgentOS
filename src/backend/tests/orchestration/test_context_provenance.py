"""System-provided orchestration hints must not masquerade as user input."""

from core.agent.context.messages.adapter import AgentScopeContextAdapter
from core.agent.context.messages.history import session_to_msgs
from core.agent.turn.preparation.skills import build_skill_injection
from orchestration.plans.mode import _build_plan_generation_messages


def test_plan_generation_policy_attachment_and_task_keep_distinct_provenance():
    rows = _build_plan_generation_messages(
        "PLAN-SYSTEM-RULE",
        "REAL-USER-TASK",
        "FILE-EVIDENCE",
    )
    messages = session_to_msgs(rows)
    items = AgentScopeContextAdapter().items_from_messages(messages)

    assert [item.kind for item in items] == [
        "system_rule",
        "attachment",
        "user_input",
    ]
    assert [(item.origin, item.trust) for item in items] == [
        ("harness:plan_generation", "system"),
        ("user:uploaded_files", "user"),
        ("user:chat", "user"),
    ]
    assert messages[-1].get_text_content() == "用户任务：REAL-USER-TASK"


def test_explicit_skill_capability_hint_is_a_system_reminder():
    row = build_skill_injection(
        {
            "mcp_ids": ["search"],
            "plugin_name": "Research",
            "chat_mode": "fast",
        }
    )

    assert row is not None
    item = AgentScopeContextAdapter().items_from_messages(session_to_msgs([row]))[0]
    assert item.kind == "reminder"
    assert item.origin == "harness:explicit_invocation"
    assert item.trust == "system"

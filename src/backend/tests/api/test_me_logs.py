"""Personal call logs (/v1/me/logs) show their owner everything and nobody else anything."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from api.routes.v1.me_logs import router
from core.foundation.db.models import ChatMessage, ChatSession, SkillCallLog, SubAgentCallLog, ToolCallLog
from tests.http_support import make_api_client, make_user


@pytest.fixture
def seeded(db_session):
    """One tool log for each of two users + one subagent tree for alice + two chat messages for alice."""
    now = datetime.utcnow()
    db_session.add_all(
        [
            ToolCallLog(id="t_alice", user_id="alice", tool_name="internet_search",
                        status="success", source="main_agent", chat_id="c1",
                        created_at=now),
            ToolCallLog(id="t_bob", user_id="bob", tool_name="bash",
                        status="failed", source="main_agent", created_at=now),
            SubAgentCallLog(id="sa_root", user_id="alice", subagent_name="planner",
                            status="success", created_at=now),
            SubAgentCallLog(id="sa_child", user_id="alice", subagent_name="planner",
                            status="success", parent_subagent_log_id="sa_root",
                            step_index=1, created_at=now),
            ToolCallLog(id="t_sub", user_id="alice", tool_name="read_file",
                        status="success", source="subagent",
                        subagent_log_id="sa_child", created_at=now),
            SkillCallLog(id="sk_alice", user_id="alice", skill_id="reports",
                         skill_name="报告生成", invocation_type="run_script",
                         script_args={"format": "docx"}, script_stdout="done",
                         status="success", source="subagent",
                         subagent_log_id="sa_child", created_at=now),
            SkillCallLog(id="sk_bob", user_id="bob", skill_id="private",
                         skill_name="他人技能", invocation_type="view",
                         status="success", source="main_agent", created_at=now),
            ChatSession(chat_id="c1", user_id="alice", title="会话一"),
            ChatSession(chat_id="c2", user_id="bob", title="别人的"),
            ChatMessage(message_id="m1", chat_id="c1", role="assistant", content="", model="deepseek",
                        usage={"prompt_tokens": 10, "completion_tokens": 5},
                        created_at=now - timedelta(days=1)),
            ChatMessage(message_id="m2", chat_id="c1", role="assistant", content="", model="deepseek",
                        usage={"prompt_tokens": 7, "completion_tokens": 3}, created_at=now),
            ChatMessage(message_id="m3", chat_id="c2", role="assistant", content="", model="qwen",
                        usage={"prompt_tokens": 999, "completion_tokens": 999},
                        created_at=now),
        ]
    )
    db_session.commit()


@pytest.fixture
def get(db_session, seeded, monkeypatch):
    def request(path, user_id="alice"):
        client = make_api_client(
            router, db_session=db_session, user=make_user(user_id), monkeypatch=monkeypatch
        )
        return client.get("/v1/me/logs" + path)

    return request


@pytest.mark.parametrize(
    "path,key,expected",
    [
        ("/tools", "id", {"t_alice", "t_sub"}),
        ("/skills", "id", {"sk_alice"}),
        ("/subagents", "id", {"sa_root"}),  # child steps only show inside their parent
        ("/usage", "message_id", {"m1", "m2"}),
    ],
)
def test_lists_show_only_own_rows(get, path, key, expected):
    items = get(path).json()["data"]["items"]
    assert {item[key] for item in items} == expected
    if path == "/tools":
        assert next(i for i in items if i["id"] == "t_alice")["session_title"] == "会话一"


@pytest.mark.parametrize("path", ["/tools/t_alice", "/skills/sk_alice", "/subagents/sa_root"])
def test_details_are_hidden_from_other_users(get, path):
    assert get(path).json()["data"]["id"] == path.rsplit("/", 1)[1]
    assert get(path, "bob").status_code == 404


def test_subagent_detail_includes_subtree(get):
    data = get("/subagents/sa_root").json()["data"]
    assert [s["id"] for s in data["child_steps"]] == ["sa_child"]
    assert [t["id"] for t in data["tool_calls"]] == ["t_sub"]
    assert [s["id"] for s in data["skill_calls"]] == ["sk_alice"]


def test_usage_summary_by_model(get):
    assert get("/usage/summary?group_by=model").json()["data"] == [
        {
            "group_key": "deepseek",
            "total_requests": 2,
            "prompt_tokens": 17,
            "completion_tokens": 8,
            "total_tokens": 25,
        }
    ]

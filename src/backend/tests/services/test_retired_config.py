"""Retired chart and batch configuration is removed without touching anything else."""

from core.foundation.db.models import (
    AdminMcpServer,
    AdminSkill,
    ChatRun,
    ChatSession,
    ToolEffectLedger,
)
from core.foundation.db.upgrades.batch_retirement import retire_batch_execution
from core.foundation.db.upgrades.retire_chart_mcp import retire_chart_mcp
from core.models import repository

_SKILL = "---\nname: analyst\nmcp_servers: generate_chart_tool, internet_search\n---\nMention generate_chart_tool here.\n"


def test_chart_retirement_strips_bindings_but_keeps_skill_text(db_session):
    db_session.add_all(
        [
            AdminMcpServer(server_id="generate_chart_tool", display_name="Chart"),
            AdminMcpServer(server_id="internet_search", display_name="Search"),
            AdminSkill(
                skill_id="s",
                display_name="s",
                description="d",
                skill_content=_SKILL,
                allowed_tools=["generate_chart_tool", "web_fetch"],
            ),
        ]
    )
    db_session.commit()
    retire_chart_mcp(db_session.connection())
    assert retire_chart_mcp(db_session.connection()) == {}
    db_session.expire_all()
    assert [row.server_id for row in db_session.query(AdminMcpServer)] == ["internet_search"]
    skill = db_session.get(AdminSkill, "s")
    assert skill.allowed_tools == ["web_fetch"]
    header, body = skill.skill_content.split("---")[1:]
    assert "generate_chart_tool" not in header and "internet_search" in header
    assert body == "\nMention generate_chart_tool here.\n"
    assert "chart" not in {r["role_key"] for r in repository.list_role_assignments(db_session)}


def test_batch_retirement_deletes_only_batch_runs(db_session):
    db_session.add(ChatSession(chat_id="c", user_id="u", title="t"))
    for kind in ("batch_item", "plan_execute"):
        db_session.add(
            ChatRun(
                run_id=kind,
                chat_id="c",
                user_id="u",
                message_id=f"m-{kind}",
                status="needs_attention",
                request_payload={"kind": kind},
            )
        )
        db_session.add(
            ToolEffectLedger(
                effect_id=f"e-{kind}",
                result_id=f"r-{kind}",
                run_id=kind,
                operation_seq=1,
                event_type="intent",
                tool_name="web_fetch",
                args_hash="a" * 64,
                redacted_args={},
                recovery_policy="never_replay",
            )
        )
    db_session.commit()
    result = retire_batch_execution(db_session.connection())
    assert (result["chat_runs"], result["tool_effect_ledger"]) == (1, 1)
    assert not any(retire_batch_execution(db_session.connection()).values())
    assert [run.run_id for run in db_session.query(ChatRun)] == ["plan_execute"]
    assert [row.run_id for row in db_session.query(ToolEffectLedger)] == ["plan_execute"]

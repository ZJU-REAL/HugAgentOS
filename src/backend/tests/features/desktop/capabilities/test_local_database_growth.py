"""The device database stores a large value once and writes only when something changed."""

from dataclasses import replace

from core.foundation.db.models import AdminSkill, ContentBlock
from features.desktop.capabilities import change_sync, registry, runtime
from features.desktop.capabilities.agents import AgentDefinition
from features.desktop.capabilities.local_projection import sync_local_skills
from features.desktop.capabilities.runtime import state as runtime_state
from features.desktop.models import DeviceCapabilityTransaction
from tests.features.desktop.capabilities._cloud_identity import skill_md
from tests.features.desktop.capabilities.test_capability_change_sync import (  # noqa: F401
    NEWS, USER, _cloud_copy, _commit, _preview, _publish_news, client, cloud,
)
from tests.features.desktop.capabilities.test_runtime_recovery import durable_index  # noqa: F401
from tests.features.desktop.capabilities.test_runtime_scopes import setup  # noqa: F401

TOOLS = [{"name": "query", "description": "说明" * 2000}]


def _rows(prefix):
    with registry._session() as db:
        return {
            row.id: row.payload
            for row in db.query(ContentBlock).filter(ContentBlock.id.startswith(prefix, autoescape=True))
        }


def test_runs_share_tool_definitions_and_agent_instructions(setup):  # noqa: F811
    binding = {"install_id": "mcp:local:db", "manifest_tools": TOOLS, "config_digest": "x"}
    agent = AgentDefinition(agent_id="a_1", name="A", system_prompt="指令" * 2000)
    for run_id in ("run-1", "run-2"):
        run = runtime.prepare(run_id, "owner", skill_ids=["cloud-a"])
        runtime_state.save(replace(run, mcp_bindings={"db": binding, "db2": binding}, mcp_frozen=True))
        assert runtime.get(run_id).mcp_bindings["db"] == binding == runtime.get(run_id).mcp_bindings["db2"]
        runtime.pin_agent_definition(run_id, "owner", agent)
        again = runtime.pin_agent_definition(run_id, "owner", replace(agent, system_prompt="changed"))
        assert again.system_prompt == agent.system_prompt
    assert len(_rows("desktop_capability_shared:")) == 2
    assert all(len(str(p)) < 6000 for p in _rows("desktop_capability_run:").values())
    assert runtime.references("agent", "local", "a_1") == ["run-1", "run-2"]
    assert runtime.references("agent", "local", "a-1") == []
    assert runtime.references("skill", run.profile, "cloud-a") == ["run-1", "run-2"]
    assert runtime.references("skill", run.profile, "cloud-a", "other-revision") == []


def test_snapshot_that_holds_its_tools_itself_is_still_read(setup):  # noqa: F811
    run = runtime.prepare("old", "owner", skill_ids=[])
    old = replace(run, mcp_bindings={"db": {"install_id": "mcp:local:db", "manifest_tools": TOOLS}})
    with registry._session() as db:
        db.get(ContentBlock, "desktop_capability_run:" + runtime_state._snapshot_key("old")).payload = old.to_dict()
    assert runtime.get("old") == old


def test_repeated_comparisons_keep_one_record_and_a_submitted_one_drops_the_files(client, monkeypatch):  # noqa: F811
    folder = _publish_news(**{"query.json": "{}"})
    _cloud_copy(monkeypatch, {}, exists=False)
    first = _preview(client)
    assert _preview(client)["preview_id"] == first["preview_id"]
    folder.joinpath("query.json").write_text("edited")
    second = _preview(client)
    assert second["preview_id"] != first["preview_id"]
    assert list(_rows("cap-change-preview:")) == ["cap-change-preview:" + second["preview_id"]]
    saved = _commit(client, second).json()["data"]
    record = change_sync._read("cap-change-preview:" + second["preview_id"])
    assert set(record) == {"user_id", "profile", "request_hash", "result"} and record["user_id"] == USER
    # The same versions again are a new comparison: its request must not replay the finished one.
    assert _preview(client)["preview_id"] != second["preview_id"]
    assert _commit(client, second).json()["data"] == saved


def test_skill_refresh_without_changes_writes_nothing(client):  # noqa: F811
    with registry._session() as db:
        AdminSkill.__table__.create(db.get_bind(), checkfirst=True)
    with registry._session() as db:
        db.add(AdminSkill(skill_id="shared", display_name="Shared", description="s", is_enabled=True,
                          skill_content=skill_md("shared", "Body"), dependencies={"python": ["x"]}))
    sync_local_skills()
    installed, generation = registry.get("skill:local:shared"), registry.generation()
    assert installed.ready and installed.payload["runtime_dependencies"] == {"python": ["x"]}
    sync_local_skills()
    assert registry.generation() == generation
    assert registry.get("skill:local:shared") == installed


def test_transaction_log_keeps_the_last_settled_and_the_open_entries(index_db):
    def attempt(phase, iid="skill:local:a"):
        tx = registry.begin_transaction(iid, 1)
        if phase:
            registry.advance_transaction(tx, phase, error="x" if phase == "failed" else None)
        return tx

    other = attempt("committed", "skill:local:b")
    attempt("failed")
    last_failed = attempt("failed")
    with index_db() as db:
        assert {row.tx_id for row in db.query(DeviceCapabilityTransaction)} == {other, last_failed}
    attempt("committed")
    interrupted, committed = attempt(None), attempt("committed")
    with index_db() as db:
        assert {row.tx_id for row in db.query(DeviceCapabilityTransaction)} == {other, interrupted, committed}
    assert [tx["tx_id"] for tx in registry.open_transactions("skill:local:a")] == [interrupted]
    assert registry.open_transactions("skill:local:b") == []

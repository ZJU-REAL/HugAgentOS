"""Autonomous loop phases retain durable root ownership and independent snapshots."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
import core.capabilities.catalog.api as catalog
from core.capabilities.mcp.service import McpServerConfigService
from core.capabilities.skills import loader_factory as loader_factory_module
from core.db.engine import Base
from core.harness import log_writer
from core.harness.tool_call_context import CURRENT_RUN_BINDING
from core.llm import factory as agent_factory
from core.llm.factory.selection import capabilities as factory_capabilities
from core.llm.factory.tools import mcp_config as factory_mcp_config
import core.llm.runtime.review_text_agent as ontology_text_agent
from features.desktop.bridge import gateway as bridge_gateway
from features.desktop.capabilities import runtime
import orchestration.loops.driver as driver
import orchestration.loops.planner as planner
import orchestration.loops.requirements as loop_evaluator
import orchestration.loops.reviewer as loop_reviewer
from orchestration.loops.constants import DONE
from orchestration.loops.requirements import GoalSpec
from tests.features.desktop.capabilities._cloud_identity import publish_local_skill, skill_md
from tests.features.desktop.capabilities.test_runtime_recovery import durable_index  # noqa: F401
from tests.ontology.test_ontology_reviewer import _disable_audit, _runtime
from tests.orchestration.test_autonomous_loop_driver import Harness


@pytest.mark.asyncio
async def test_actual_loop_scout_then_two_workers_use_separate_factory_snapshots(
    durable_index, caps_root, isolated_local_skills, monkeypatch
):
    with durable_index() as db:
        Base.metadata.create_all(db.get_bind())
    for key in ("worker-a", "worker-b"):
        publish_local_skill(key, body=skill_md(key, key + "\n", description="synthetic"), owner="unit")
    original_worker = driver._run_worker_iteration
    Harness(monkeypatch, [{"id": "R1", "description": "first"}, {"id": "R2", "description": "second"}])
    monkeypatch.setattr(driver, "scout_workspace", planner.scout_workspace)

    async def nonempty(*args):
        return False

    monkeypatch.setattr(planner, "_workspace_is_empty", nonempty)
    monkeypatch.setattr("core.sandbox.permissions.approval.resolve_approval_mode", lambda *a, **kw: "auto")
    monkeypatch.setattr(catalog, "get_enabled_ids", lambda *a: [])
    selected = []
    monkeypatch.setattr(factory_capabilities, "effective_main_available_skills", lambda: list(selected))
    monkeypatch.setattr(factory_capabilities, "filter_skill_ids_for_user", lambda ids, uid: ids)
    monkeypatch.setattr(factory_capabilities, "_mcp_ids_bound_to_skills", lambda *a: [])
    monkeypatch.setattr(loader_factory_module, "get_skill_loader", lambda: SimpleNamespace(get_skill_dir=lambda sid: None))
    monkeypatch.setattr(
        McpServerConfigService,
        "get_instance",
        classmethod(lambda cls: SimpleNamespace(get_all_servers=lambda **kw: {}, get_owned_servers=lambda *a, **kw: {})),
    )
    monkeypatch.setattr(bridge_gateway, "cloud_gateway_mcp_configs", lambda *a, **kw: {})
    monkeypatch.setattr(factory_mcp_config, "effective_mcp_server_keys", lambda *a, **kw: [])
    monkeypatch.setattr(factory_mcp_config, "_filter_mcp_servers_by_keys", lambda *a, **kw: {})
    original_preflight, captured, workers = runtime.preflight, [], []

    class Prepared(Exception):
        pass

    def preflight(run, **kwargs):
        assert CURRENT_RUN_BINDING.get() == ("loop-root", "journal-owner")
        kwargs["available_models"] = set()
        captured.append(original_preflight(run, **kwargs))
        raise Prepared()

    monkeypatch.setattr(runtime, "preflight", preflight)

    async def worker(**kwargs):
        selected[:] = ["worker-a" if not workers else "worker-b"]
        workers.append(kwargs)
        try:
            await original_worker(**kwargs)
        except Prepared:
            return {"text": "completed", "tokens": 1, "tool_calls": 1}
        raise AssertionError("must reach the real factory preflight")

    monkeypatch.setattr(driver, "_run_worker_iteration", worker)
    token = CURRENT_RUN_BINDING.set(("loop-root", "journal-owner"))
    try:
        result = await driver.run_autonomous_loop(
            loop_id="persistent-loop",
            user_id="unit",
            goal_spec=GoalSpec(objective="synthetic", acceptance_criteria=["done"]),
            budget=driver.LoopBudget(),
            session_id="shared-workspace",
        )
    finally:
        CURRENT_RUN_BINDING.reset(token)
    assert result.status == "completed", result.reason
    assert len(captured) == 3 and len({run.scope_id for run in captured}) == 3 and len({run.view_dir for run in captured}) == 3
    assert all(run.scope_id and run.run_id == "loop-root" for run in captured)
    assert captured[0].dependency_report["nodes"] == []
    assert {n["install_id"] for n in captured[1].dependency_report["nodes"]} == {"skill:local:worker-a"}
    assert {n["install_id"] for n in captured[2].dependency_report["nodes"]} == {"skill:local:worker-b"}
    for run in captured:
        assert runtime.get("loop-root", scope_id=run.scope_id).to_dict() == run.to_dict()
    assert runtime.get("loop-root") is None
    assert all(call["session_id"] == "shared-workspace" for call in workers)
    assert workers[0]["capability_scope"] == driver._loop_scope("persistent-loop", "worker", 1, "R1")
    assert workers[1]["capability_scope"] == driver._loop_scope("persistent-loop", "worker", 2, "R2")


@pytest.mark.asyncio
async def test_resumed_loop_uses_persisted_iteration_and_distinct_review_scopes(monkeypatch):
    Harness(monkeypatch, [{"id": "R1", "description": "pending"}])
    ledger = driver._new_ledger("same goal", [{"id": "R1", "description": "pending"}])
    ledger.update(iteration=7, loop_id="durable-loop", criteria=["done"])
    calls = []

    async def worker(**kw):
        calls.append(("worker", kw))
        return {"text": "done", "tokens": 1, "tool_calls": 1}

    async def review(**kw):
        calls.append(("confirm" if kw.get("second_pass") else "review", kw))
        return {"verdict": DONE, "evidence": "synthetic", "feedback": ""}

    monkeypatch.setattr(driver, "_run_worker_iteration", worker)
    monkeypatch.setattr(driver, "review_requirement", review)
    token = CURRENT_RUN_BINDING.set(("durable-root", "owner"))
    try:
        for _ in range(2):
            result = await driver.run_autonomous_loop(
                loop_id="durable-loop", user_id="unit", goal_spec=GoalSpec(objective="same goal"),
                budget=driver.LoopBudget(), session_id="same-workspace", load_ledger=lambda: deepcopy(ledger),
            )
            assert result.status == "completed"
    finally:
        CURRENT_RUN_BINDING.reset(token)
    assert [phase for phase, _ in calls] == ["worker", "review", "confirm"] * 2
    first_scopes = [kw["capability_scope"] for _, kw in calls[:3]]
    assert len(set(first_scopes)) == 3 and first_scopes == [kw["capability_scope"] for _, kw in calls[3:]]
    for phase, kw in calls:
        assert kw["capability_scope"] == driver._loop_scope("durable-loop", phase, 8, "R1")
        assert kw["session_id"] == "same-workspace"


@pytest.mark.asyncio
@pytest.mark.parametrize("helper", ["planner", "judge"])
async def test_text_helpers_partition_factory_audit_scope(monkeypatch, helper):
    captured = []

    class Captured(Exception):
        pass

    async def factory(**kw):
        captured.append(kw)
        assert CURRENT_RUN_BINDING.get() == ("root", "owner")
        raise Captured()

    monkeypatch.setattr(agent_factory, "create_agent_executor", factory)
    token = CURRENT_RUN_BINDING.set(("root", "owner"))
    try:
        for parent_scope in ("iteration-1", "iteration-2", "iteration-1"):
            with pytest.raises(Captured):
                if helper == "planner":
                    await planner._plan_llm_once("synthetic", model_name=None, user_id="unit", capability_scope=parent_scope)
                elif helper == "judge":
                    await loop_evaluator._judge_once("synthetic", model_name=None, user_id="unit", capability_scope=parent_scope)
                else:
                    await ontology_text_agent.run_text_agent(
                        "synthetic", model_name=None, model_provider_id=None, user_id="unit", runtime={}, capability_scope=parent_scope
                    )
    finally:
        CURRENT_RUN_BINDING.reset(token)
    assert all(kw["disable_tools"] and kw["capability_scope"] for kw in captured)
    assert captured[0]["capability_scope"] == captured[2]["capability_scope"] != captured[1]["capability_scope"]
    assert all(kw["capability_scope"] not in ("iteration-1", "iteration-2") for kw in captured)


@pytest.mark.asyncio
async def test_loop_reviewer_forwards_exact_durable_scope_to_factory(monkeypatch):
    captured = []

    async def factory(**kw):
        captured.append(kw)
        raise RuntimeError("synthetic stop before model")

    async def noop(*a, **kw):
        return "log"

    monkeypatch.setattr(agent_factory, "create_agent_executor", factory)
    monkeypatch.setattr(log_writer, "start_subagent_log", noop)
    monkeypatch.setattr(log_writer, "finish_subagent_log", noop)
    await loop_reviewer.review_requirement(
        objective="goal", requirement_desc="requirement", acceptance_criteria=["done"],
        worker_summary="work", session_id="same-workspace", user_id="unit", capability_scope="durable-review-scope",
    )
    assert len(captured) == 1
    assert captured[0]["capability_scope"] == "durable-review-scope"
    assert captured[0]["sandbox_session_id"] == "same-workspace"

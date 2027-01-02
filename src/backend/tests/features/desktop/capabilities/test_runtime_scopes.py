"""Read-only repository probe, synthetic temporary capability data only."""

import hashlib
from contextlib import nullcontext
from types import SimpleNamespace

import core.runs.tool_effects.adapters as tool_effect_recovery
import orchestration.plans.execution as plan_execution
import orchestration.plans.progress as plan_progress
import pytest
from agentscope.message import TextBlock
from agentscope.tool import ToolResponse
from core.agent.assembly import AgentRequest, create_agent_executor
from core.agent.subagents import dispatch as subagent_tool
from core.agent.subagents import dispatch_log
from core.agent.subagents.dispatch import _child_capability_runtime
from core.agent.subagents.execution import SubagentResult
from core.capabilities.manifest_protocol import skill_content_hash
from core.capabilities.reference import cloud_ref, profile_id
from core.foundation.db.engine import Base
from core.foundation.db.models import ContentBlock
from core.foundation.harness.capability_errors import (
    CloudUnavailable,
    IntegrityFailed,
    PackageMissing,
    PermissionDenied,
)
from core.foundation.harness.tool_call_context import CURRENT_RUN_BINDING, CURRENT_TOOL_CALL_ID
from core.models import config as model_config
from core.runs.tool_effects.errors import ToolEffectError
from features.desktop.bridge import identity as bridge_identity
from features.desktop.bridge import skills as cloud_skills
from features.desktop.capabilities import registry, runtime, skill_account, skill_candidates
from features.desktop.capabilities.agents import AgentDefinition
from tests.db_support import share_factory, share_session
from tests.features.desktop.capabilities._cloud_identity import skill_md
from tests.features.desktop.capabilities.test_runtime_recovery import _zip, durable_index, state


@pytest.fixture
def setup(durable_index, caps_root, monkeypatch):
    st = state("a")
    monkeypatch.setattr(bridge_identity, "get_state", lambda: st)
    monkeypatch.setattr(bridge_identity, "ensure_current_authorization", lambda *_: None)
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: "owner")
    monkeypatch.setattr(skill_candidates, "builtin_candidates", lambda: [])
    for name in ("cloud-a", "cloud-b"):
        body = skill_md(name, name, description="synthetic")
        inst = registry.upsert(
            profile_id=profile_id(st["cloud_base"], "a"),
            ref=cloud_ref(st["cloud_base"], "skill", name, scope="shared"),
            content_hash=skill_content_hash(body, {}),
        )
        monkeypatch.setattr(
            cloud_skills, "_download", lambda *_, body=body: _zip({"SKILL.md": body})
        )
        cloud_skills.prepare_one(st, inst.install_id)
    return st


def test_scoped_steps_keep_independent_bindings_and_reports(setup):
    first_scope = runtime.child_scope("", "plan", "plan-1", "step-a")
    second_scope = runtime.child_scope("", "plan", "plan-1", "step-b")
    assert first_scope != second_scope and first_scope == runtime.child_scope(
        "", "plan", "plan-1", "step-a"
    )
    assert len(runtime.child_scope(first_scope, "subagent", "call-1", "agent-a")) <= 80
    first = runtime.preflight(
        runtime.prepare("root-run", "owner", skill_ids=["cloud-a"], scope_id=first_scope),
        available_models=set(),
    )
    first_saved = first.to_dict()
    second = runtime.preflight(
        runtime.prepare("root-run", "owner", skill_ids=["cloud-b"], scope_id=second_scope),
        available_models=set(),
    )
    assert first.run_id == second.run_id == "root-run"
    assert first.scope_id != second.scope_id and first.view_dir != second.view_dir
    assert set(first.bindings) == {"cloud-a"} and set(second.bindings) == {"cloud-b"}
    assert runtime.get("root-run", scope_id=first_scope).to_dict() == first_saved
    assert runtime.get("root-run") is None
    assert runtime.view_for_execution("root-run", "owner", scope_id=second_scope) == second.view_dir
    assert runtime.frozen_loader(second).get_skill_dir("cloud-a") is None
    assert runtime.references("skill", second.profile, "cloud-b") == ["root-run"]


def test_same_scope_replay_retains_revision_and_rechecks_identity(setup, monkeypatch):
    scope = runtime.child_scope("", "subagent", "durable-call", "agent-a")
    saved = runtime.prepare("root-run", "owner", skill_ids=["cloud-a"], scope_id=scope).to_dict()
    assert (
        runtime.prepare("root-run", "owner", skill_ids=["cloud-a"], scope_id=scope).to_dict()
        == saved
    )
    with pytest.raises(PackageMissing):
        runtime.prepare("root-run", "owner", skill_ids=["cloud-b"], scope_id=scope)
    with pytest.raises(PermissionDenied):
        runtime.prepare("root-run", "other", skill_ids=["cloud-a"], scope_id=scope)
    monkeypatch.setattr(bridge_identity, "get_state", lambda: state("b"))
    with pytest.raises((PermissionDenied, CloudUnavailable)):
        runtime.prepare("root-run", "owner", skill_ids=["cloud-a"], scope_id=scope)


def test_agent_snapshots_pin_per_scope_and_legacy_root_key_is_unchanged(setup):
    a = AgentDefinition(agent_id="same-agent", name="A", system_prompt="v1")
    b = AgentDefinition(agent_id="same-agent", name="A", system_prompt="v2")
    first_scope, second_scope = runtime.child_scope("", "plan", "p", "step-a"), runtime.child_scope(
        "", "plan", "p", "step-b"
    )
    runtime.pin_agent_definition("root-run", "owner", a, scope_id=first_scope)
    runtime.pin_agent_definition("root-run", "owner", b, scope_id=second_scope)
    assert (
        runtime.pin_agent_definition("root-run", "owner", b, scope_id=first_scope).system_prompt
        == "v1"
    )
    runtime.pin_agent_definition("legacy", "owner", a)
    legacy = runtime.prepare("legacy", "owner", skill_ids=[])
    with registry._session() as db:
        assert db.get(
            ContentBlock, "desktop_capability_run:" + hashlib.sha256(b"legacy").hexdigest()
        )
        assert db.get(
            ContentBlock,
            "desktop_capability_agent:" + hashlib.sha256(b"legacy:same-agent").hexdigest(),
        )
    assert legacy.scope_id == ""


def test_tool_scope_recovery_allows_proven_root_and_rejects_children_and_unknown(setup):
    root_run = runtime.prepare("root-run", "owner", skill_ids=[])
    child = runtime.prepare(
        "root-run",
        "owner",
        skill_ids=["cloud-a"],
        scope_id=runtime.child_scope("", "subagent", "call-1", "agent"),
    )
    runtime.record_tool_scope(root_run, "root-tool", "view_text_file")
    runtime.record_tool_scope(root_run, "root-tool", "view_text_file")
    runtime.record_tool_scope(child, "child-tool", "view_text_file")
    runtime.require_root_tool_scope("root-run", "owner", "root-tool", "view_text_file")
    for call in (
        lambda: runtime.require_root_tool_scope(
            "root-run", "owner", "child-tool", "view_text_file"
        ),
        lambda: runtime.require_root_tool_scope(
            "root-run", "owner", "unknown-old-tool", "view_text_file"
        ),
        lambda: runtime.record_tool_scope(child, "root-tool", "view_text_file"),
        lambda: runtime.record_tool_scope(child, "", "view_text_file"),
    ):
        with pytest.raises(IntegrityFailed):
            call()


@pytest.mark.asyncio
async def test_actual_plan_steps_use_stable_independent_scopes(setup, monkeypatch):
    steps = [
        SimpleNamespace(
            step_id=f"step-{name}",
            step_order=n,
            title=name,
            expected_tools=[],
            expected_skills=[f"cloud-{name}"],
            expected_agents=[],
        )
        for n, name in enumerate(("a", "b"), 1)
    ]
    plan = SimpleNamespace(
        status="approved",
        steps=steps,
        extra_data={},
        task_input="synthetic",
        title="synthetic",
        total_steps=2,
    )

    class Service:
        def __init__(self, db):
            pass

        def get_plan(self, *_):
            return plan

        def update_plan(self, *a, **kw):
            plan.status = kw.get("status", plan.status)

        def update_step(self, *a, **kw):
            pass

    async def noop(*a, **kw):
        return None

    async def history(*a, **kw):
        return []

    async def reply(*a, **kw):
        return SimpleNamespace(content="synthetic done")

    captured = []

    async def create(request):
        assert CURRENT_RUN_BINDING.get() == ("root-run", "ledger-owner")
        prepared = runtime.prepare(
            request.run_id,
            request.current_user_id,
            skill_ids=request.enabled_skill_ids,
            scope_id=request.capability_scope,
        )
        runtime.preflight(prepared, available_models=set())
        captured.append(
            (request.run_id, request.capability_scope, tuple(request.enabled_skill_ids))
        )
        return SimpleNamespace(state=SimpleNamespace(context=[]), reply=reply), []

    for attr, val in (
        ("PlanService", Service),
        ("create_agent_executor", create),
        ("_prepare_history", history),
        ("_resolve_plugin_capabilities", lambda db, uid, sids, mids: (sids, mids, [])),
        ("_load_visible_agents", lambda *a: []),
        ("_build_file_context", lambda *a, **kw: ""),
        ("build_plan_header_lines", lambda *a: ([], [])),
        ("build_step_instruction", lambda step, *a, **kw: step.step_id),
        ("is_run_cancelled", lambda *a: False),
        ("_plan_status", lambda db, plan_id: plan.status),
    ):
        for module in (plan_execution, plan_progress):
            if hasattr(module, attr):
                monkeypatch.setattr(module, attr, val)
    monkeypatch.setattr(plan_execution.log_writer, "start_subagent_log", noop)
    monkeypatch.setattr(plan_execution.log_writer, "finish_subagent_log", noop)
    monkeypatch.setattr(
        "core.foundation.observability.log_context.subagent_scope", lambda *a, **kw: nullcontext()
    )
    monkeypatch.setattr(
        "core.workspace.projects.edition.build_project_ctx_from_chat_id", lambda *a: None
    )
    monkeypatch.setattr(
        "core.ontology.enforcement.runtime_policy.build_user_ontology_runtime",
        lambda **kw: (False, {}),
    )
    noop_db = lambda *_a, **_k: None  # noqa: E731
    share_session(
        monkeypatch,
        SimpleNamespace(
            refresh=noop_db, expunge=noop_db, expunge_all=noop_db, commit=noop_db, rollback=noop_db
        ),
    )
    binding = CURRENT_RUN_BINDING.set(("root-run", "ledger-owner"))
    try:
        for _ in range(2):
            plan.status = "approved"
            events = [
                e
                async for e in plan_execution.astream_execute_plan(
                    plan_id="plan-1", user_id="owner", run_id="root-run"
                )
            ]
            assert not any(e["type"] == "plan_error" for e in events)
            assert events[-1]["completed_steps"] == 2
    finally:
        CURRENT_RUN_BINDING.reset(binding)
    assert captured[:2] == captured[2:] and captured[0][1] != captured[1][1]


def test_subagent_scope_uses_durable_call_not_presentation_id(setup):
    parent = {
        "run_id": "root-run",
        "journal_owner": "owner-token",
        "capability_scope": "parent-scope",
    }
    with pytest.raises(IntegrityFailed):
        _child_capability_runtime(parent, "agent-a")
    binding = CURRENT_TOOL_CALL_ID.set("persisted-call-a")
    try:
        first = _child_capability_runtime(parent, "agent-a")
        assert first == _child_capability_runtime(parent, "agent-a")
        assert (
            first["capability_scope"]
            != _child_capability_runtime(parent, "agent-b")["capability_scope"]
        )
    finally:
        CURRENT_TOOL_CALL_ID.reset(binding)
    assert (first["run_id"], first["journal_owner"]) == (parent["run_id"], parent["journal_owner"])
    assert parent["capability_scope"] == "parent-scope"


@pytest.mark.asyncio
async def test_actual_factory_pins_scope_without_changing_durable_binding(
    setup, monkeypatch, durable_index
):
    Base.metadata.create_all(durable_index.kw["bind"])
    monkeypatch.setattr(model_config, "SessionLocal", durable_index)
    monkeypatch.setattr(model_config.ModelConfigService, "_instance", None)
    monkeypatch.setattr(
        "core.workspace.sandbox.permissions.approval.resolve_approval_mode", lambda *a, **kw: "auto"
    )

    class ConfigurationReached(Exception):
        pass

    def stop(*_args, **_kwargs):
        raise ConfigurationReached()

    monkeypatch.setattr("core.agent.assembly.prompts.system.build_subagent_system_prompt", stop)
    definition = AgentDefinition(agent_id="agent-a", name="A", system_prompt="frozen")
    binding = CURRENT_RUN_BINDING.set(("root-run", "ledger-owner"))
    try:
        with pytest.raises(ConfigurationReached):
            await create_agent_executor(
                AgentRequest(
                    user_agent=definition,
                    current_user_id="owner",
                    capability_scope="child-scope",
                    disable_tools=True,
                )
            )
        assert CURRENT_RUN_BINDING.get() == ("root-run", "ledger-owner")
    finally:
        CURRENT_RUN_BINDING.reset(binding)
    changed = AgentDefinition(agent_id="agent-a", name="A", system_prompt="new")
    for scope, prompt in (("child-scope", "frozen"), ("", "new")):
        pinned = runtime.pin_agent_definition("root-run", "owner", changed, scope_id=scope)
        assert pinned.system_prompt == prompt


@pytest.mark.asyncio
async def test_recovery_adapter_executes_proven_root_but_never_rebuilds_child(setup, monkeypatch):
    root_run = runtime.prepare("root-run", "owner", skill_ids=[])
    child = runtime.prepare("root-run", "owner", skill_ids=["cloud-a"], scope_id="child-scope")
    runtime.record_tool_scope(root_run, "root-tool", "view_text_file")
    runtime.record_tool_scope(child, "child-tool", "view_text_file")

    class Db:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def get(self, *a):
            return SimpleNamespace(
                recovery_snapshot={"worker_args": {"context": {}}},
                request_payload={},
                user_id="owner",
                chat_id="synthetic-chat",
            )

    made = []

    async def call_tool(tc, st):
        yield ToolResponse(content=[TextBlock(type="text", text="synthetic recovered")])

    async def create(request):
        made.append(request)
        return (
            SimpleNamespace(
                state=SimpleNamespace(apply_request_context=lambda *a: None),
                toolkit=SimpleNamespace(call_tool=call_tool),
            ),
            [],
        )

    share_factory(monkeypatch, Db)
    monkeypatch.setattr("core.agent.assembly.create_agent_executor", create)
    intent = SimpleNamespace(
        run_id="root-run",
        tool_name="view_text_file",
        tool_call_id="root-tool",
        effect_id="effect-root",
        redacted_args={},
    )
    assert (await tool_effect_recovery.replay_tool_intent(intent))["tool_response"] and len(
        made
    ) == 1
    for bad_call_id in ("child-tool", "old-unproven-tool"):
        intent.tool_call_id = bad_call_id
        with pytest.raises(ToolEffectError, match="original capability scope"):
            await tool_effect_recovery.replay_tool_intent(intent)
    assert len(made) == 1


@pytest.mark.asyncio
async def test_registered_child_dispatch_has_scope_even_without_sse(setup, monkeypatch):
    registered, captured = {}, []
    toolkit = SimpleNamespace(append=lambda tool: registered.update(call=tool._func))

    async def worker(work):
        captured.append(work.parent_runtime)
        return SubagentResult(True, "synthetic child")

    async def noop(*a, **kw):
        return None

    monkeypatch.setattr(subagent_tool, "run_subagent", worker)
    monkeypatch.setattr(dispatch_log.log_writer, "start_subagent_log", noop)
    monkeypatch.setattr(dispatch_log.log_writer, "finish_subagent_log", noop)
    monkeypatch.setattr(subagent_tool.subagent_sessions, "save", noop)
    parent = {
        "run_id": "root-run",
        "journal_owner": "ledger-owner",
        "capability_scope": "plan-scope",
    }
    subagent_tool.register_call_subagent(
        toolkit,
        subagent_tool.SubagentDispatcher(
            {"agent-a": {"agent_id": "agent-a", "name": "A"}}, "owner", parent_runtime=parent
        ),
    )
    binding = CURRENT_TOOL_CALL_ID.set("persisted-tool-call")
    try:
        await registered["call"]("agent-a", "synthetic task")
    finally:
        CURRENT_TOOL_CALL_ID.reset(binding)
    assert len(captured) == 1
    assert captured[0]["capability_scope"] == runtime.child_scope(
        "plan-scope", "subagent", "persisted-tool-call", "agent-a"
    )
    assert (captured[0]["run_id"], captured[0]["journal_owner"]) == ("root-run", "ledger-owner")
    assert (await registered["call"]("agent-a", "synthetic task")).state.value == "error" and len(
        captured
    ) == 1

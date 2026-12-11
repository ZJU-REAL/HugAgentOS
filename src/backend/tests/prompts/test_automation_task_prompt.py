"""定时任务自动执行：历史工具与专用提示词同时出现，其他场景都不出现。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.deps import require_system_settings
from api.routes.v1 import prompt_management
from core.agent_runtime import prepare_main
from core.db.engine import get_db
from core.llm import prompt_rendering, prompt_versions, tools
from core.llm.factory.prompts import system as phase
from core.llm.factory.prompts.scheduled_task import _prompt_text, is_scheduled_task_turn
from core.llm.factory.request import AgentRequest
from tests.prompts.test_prompt_version_freshness import prompt_db  # noqa: F401

KIND = "automation_task"


@pytest.fixture
def assemble(monkeypatch):
    """跑真实的提示词装配阶段，只替换与本功能无关的正文和尚未接入的查询服务。"""
    monkeypatch.setattr(phase, "build_system_prompt", lambda *_a, **_k: "BASE")
    monkeypatch.setattr(phase, "build_subagent_system_prompt", lambda *_a, **_k: "CHILD")
    monkeypatch.setattr(phase, "code_capability_enabled", lambda: False)
    monkeypatch.setattr(prompt_rendering, "effective_parts", lambda kind: [{"content": f"<{kind}>"}])
    monkeypatch.setattr(
        "core.config.store.execution_options.auto_plan_entry_enabled", lambda: False
    )

    async def run(request, *, registers=True, hidden=()):
        registered, sections = [], []

        def register(_toolkit, *, user_id, chat_id):
            registered.append((user_id, chat_id))
            return registers

        monkeypatch.setattr(tools, "register_task_history_tool", register, raising=False)
        *_, prompt = await phase.system_prompt(
            request,
            _agent_ref=None, _elapsed=lambda: "0ms",
            _log=SimpleNamespace(info=lambda *a, **k: None),
            _manifest_builder=SimpleNamespace(
                add_prompt_section=lambda section_id, *a, **k: sections.append(section_id),
                prompt_section_sources=lambda: [],
            ),
            _ontology_hidden_tools=set(hidden), _ontology_runtime={}, _plan_tool_enabled=False,
            _plugin_runtime=None, _progressive=None, _sbx_sess=None, _subagent_progressive=None,
            _tool_approval_available=False, _turbo_code_exec=False, cfg=SimpleNamespace(),
            enabled_mcp_keys=[], kb_catalog_section="", loader=None,
            skill_ids_to_register=[], tool_schemas=[], toolkit=object(),
        )
        return prompt, registered, "runtime/automation_task" in sections

    return run


def _request(**overrides):
    values = dict(
        chat_id="c1", current_user_id="u1", automation_run=True, scheduled_task_turn=True
    )
    return AgentRequest(**{**values, **overrides})


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [{}, {"turbo_mode": True, "mode_spec": SimpleNamespace(
    prompt_text="MODE", prompt_kind=None, slug="m", updated_at=None)}])
async def test_scheduled_main_agent_gets_tool_and_prompt(assemble, mode):
    prompt, registered, in_manifest = await assemble(_request(**mode))
    assert registered == [("u1", "c1")]
    assert prompt.endswith("\n\n<automation_task>") and in_manifest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"automation_run": False, "scheduled_task_turn": False},  # 普通对话
        {"scheduled_task_turn": False},  # 计划步骤、循环迭代只带 automation_run
        {"user_agent": SimpleNamespace(agent_id="a"), "isolated": True},  # 子智能体
        {"disable_tools": True},
        {"chat_id": None},
        {"current_user_id": None},
    ],
)
async def test_other_agents_get_neither(assemble, overrides):
    prompt, registered, in_manifest = await assemble(_request(**overrides))
    assert registered == [] and KIND not in prompt and not in_manifest


@pytest.mark.asyncio
async def test_no_prompt_when_the_tool_is_unavailable(assemble):
    prompt, registered, in_manifest = await assemble(_request(), registers=False)
    assert registered and KIND not in prompt and not in_manifest
    prompt, registered, in_manifest = await assemble(_request(), hidden={"list_task_history"})
    assert not registered and KIND not in prompt and not in_manifest


def test_a_queued_follow_up_is_not_a_scheduled_turn():
    assert is_scheduled_task_turn({"automation_run": True})
    assert not is_scheduled_task_turn({"automation_run": True, "handoff_queue_id": "q1"})
    assert not is_scheduled_task_turn({})


@pytest.mark.asyncio
@pytest.mark.parametrize("context,expected", [({"automation_run": True}, True), ({}, False)])
async def test_main_agent_entry_marks_the_scheduled_turn(monkeypatch, context, expected):
    captured = {}

    async def create(**kwargs):
        captured.update(kwargs)
        return None, []

    monkeypatch.setattr(prepare_main.factory, "create_agent_executor", create, raising=False)
    monkeypatch.setattr(prepare_main.targets, "_resolve_mode_spec", lambda _context: None)
    turn = SimpleNamespace(
        context={"user_id": "u1", "chat_id": "c1", **context},
        memory_enabled=False, memory_workspace_id="default", mentioned_ids=[],
    )
    await prepare_main._assemble(turn, [], False)
    assert captured["scheduled_task_turn"] is expected


@pytest.fixture
def console(prompt_db):  # noqa: F811
    _url, sessions = prompt_db

    def db():
        with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(prompt_management.router)
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[require_system_settings] = lambda: None
    return TestClient(app)


def test_prompt_is_managed_from_the_console_and_takes_effect(console):
    base = "/v1/admin/prompts"
    prompt_versions.seed_from_filesystem()  # startup seeding; console reads no longer seed
    kinds = console.get(f"{base}/kinds").json()["data"]["kinds"]
    tab = next(k for k in kinds if k["key"] == KIND)
    assert tab["label"] == "定时任务" and tab["builtin"] and tab["visible"]

    # 全新库播种出来的正文就是随代码发布的默认提示词。
    seeded = console.get(f"{base}/versions/{KIND}/default").json()["data"]
    assert "list_task_history" in seeded["parts"][0]["content"]
    assert _prompt_text() == seeded["parts"][0]["content"].strip()

    part = {"part_id": KIND, "display_name": KIND, "content": "管理员改过的正文"}
    created = console.post(f"{base}/versions", json={"id": "v2", "kind": KIND, "parts": [part]})
    assert created.status_code < 300, created.text
    assert _prompt_text() != "管理员改过的正文"
    assert console.post(f"{base}/versions/{KIND}/v2/activate").status_code == 200
    assert _prompt_text() == "管理员改过的正文"

    part["content"] = "再改一次"
    updated = console.put(f"{base}/versions/{KIND}/v2", json={"kind": KIND, "parts": [part]})
    assert updated.status_code == 200, updated.text
    assert _prompt_text() == "再改一次"

    # 重启播种不会用 md 覆盖管理员的版本。
    prompt_versions.seed_from_filesystem()
    assert _prompt_text() == "再改一次"


@pytest.mark.parametrize("off", [{"is_enabled": False}, {"content": ""}])
def test_an_admin_can_turn_the_prompt_off(console, off):
    prompt_versions.seed_from_filesystem()
    assert _prompt_text()
    part = {"part_id": KIND, "display_name": KIND, "content": "正文", **off}
    saved = console.put(
        f"/v1/admin/prompts/versions/{KIND}/default", json={"kind": KIND, "parts": [part]}
    )
    assert saved.status_code == 200, saved.text
    assert _prompt_text() == ""


def test_upgrade_adds_the_prompt_to_an_already_seeded_database(prompt_db, monkeypatch):  # noqa: F811
    from core.llm import prompt_kinds

    older = {k: v for k, v in prompt_kinds.KIND_SPECS.items() if k != KIND}
    with monkeypatch.context() as before:
        before.setattr(prompt_kinds, "KIND_SPECS", older)
        prompt_versions.seed_from_filesystem()
    assert prompt_versions.get_version(KIND, "default") is None

    assert prompt_versions.seed_from_filesystem()["added"] == [f"{KIND}/default"]
    assert prompt_versions.get_active_version(KIND)["id"] == "default"

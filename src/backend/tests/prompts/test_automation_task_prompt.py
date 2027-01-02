"""定时任务自动执行：历史工具与专用提示词同时出现，其他场景都不出现。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from api.deps import require_system_settings
from api.routes.v1 import prompt_management
from core.agent import assembly
from core.agent.turn.preparation import main_agent, targets
from core.agent.turn.state import MainTurn
from core.agent.citations.allocator import AnchorAllocator
from core.foundation.db.engine import get_db
from core.agent.tools.reading import task_history_tool
from core.agent.prompt_pool import rendering as prompt_rendering
from core.agent.prompt_pool import versions as prompt_versions
from core.agent.assembly.prompts import system as phase
from core.agent.assembly.prompts.scheduled_task import _prompt_text, is_scheduled_task_turn
from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.prompts.draft import PromptDraft
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.tools.assembled import AssembledTools
from tests.prompts.test_prompt_version_freshness import prompt_db  # noqa: F401
from tests.http_support import make_api_client

KIND = "automation_task"


@pytest.fixture
def assemble(monkeypatch):
    """跑真实的提示词装配阶段，只替换与本功能无关的正文和尚未接入的查询服务。"""
    monkeypatch.setattr(phase, "build_system_prompt", lambda *_a, **_k: "BASE")
    monkeypatch.setattr(phase, "build_subagent_system_prompt", lambda *_a, **_k: "CHILD")
    monkeypatch.setattr(phase, "code_capability_enabled", lambda: False)
    monkeypatch.setattr(prompt_rendering, "effective_parts", lambda kind: [{"content": f"<{kind}>"}])
    monkeypatch.setattr(
        "core.foundation.config.store.execution_options.auto_plan_entry_enabled", lambda: False
    )

    async def run(request, *, registers=True, hidden=()):
        registered, sections = [], []

        def register(_toolkit, *, user_id, chat_id):
            registered.append((user_id, chat_id))
            return registers

        monkeypatch.setattr(task_history_tool, "register_list_task_history", register)
        draft = PromptDraft(SimpleNamespace(
            add_prompt_section=lambda section_id, *a, **k: sections.append(section_id),
            prompt_section_sources=lambda: [],
        ))
        await phase.write_system_prompt(
            request, AssemblyScope(), CapabilitySelection(),
            AssembledTools(hidden_tool_names=set(hidden)), draft, kb_catalog="",
        )
        prompt = draft.text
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
    built = []

    async def create(request, inputs):
        built.append(request)
        return SimpleNamespace(model=SimpleNamespace(model="m", context_size=1000)), []

    monkeypatch.setattr(assembly, "create_agent_executor", create, raising=False)
    monkeypatch.setattr(targets, "resolve_mode_spec", lambda _context: None)
    turn = MainTurn(
        context={"user_id": "u1", "chat_id": "c1", **context}, session_messages=[], user_message="",
        anchor_allocator=AnchorAllocator(),
    )
    await main_agent.assemble_main_agent(turn)
    assert built[0].scheduled_task_turn is expected


@pytest.fixture
def console(prompt_db):  # noqa: F811
    _url, sessions = prompt_db

    def db():
        with sessions() as session:
            yield session

    return make_api_client(prompt_management.router, overrides={get_db: db, require_system_settings: lambda: None})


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

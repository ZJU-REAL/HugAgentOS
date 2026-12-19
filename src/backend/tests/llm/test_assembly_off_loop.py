"""Assembly phases do their blocking reads in worker threads, not on the event loop."""

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from core.harness.registry import execution_account
from core.harness.registry import run_capabilities
from core.llm.factory.models import RequiredCapabilities, StickyCapabilities
from core.llm.factory.request import AgentRequest
from core.llm.factory.selection import capabilities as factory_capabilities
from core.llm.factory.turn_inputs import TurnInputs

LOG = logging.getLogger(__name__)


@dataclass
class _Agent:
    skill_ids: list = field(default_factory=list)
    mcp_server_ids: list = field(default_factory=list)
    plugin_ids: list = field(default_factory=list)
    kb_ids: list = field(default_factory=list)


async def _run_watching_loop(coro, ticks):
    """Run ``coro`` while a ticker counts how often the loop got to run."""
    stop = asyncio.Event()

    async def ticker():
        while not stop.is_set():
            ticks.append(time.perf_counter())
            await asyncio.sleep(0.005)

    task = asyncio.create_task(ticker())
    try:
        return await coro
    finally:
        stop.set()
        await task


def test_desktop_subagent_skill_download_does_not_stall_the_loop(monkeypatch):
    from core.llm.factory.selection import subagent_bindings as phase

    threads = []

    def slow_download(user_id, *, skill_keys=None, plugin_keys=None):
        threads.append(threading.get_ident())
        time.sleep(0.3)  # a cloud skill package download

    monkeypatch.setattr(run_capabilities, "has_run_capabilities", lambda: True)
    monkeypatch.setattr(run_capabilities, "ensure_cloud_ready", slow_download)
    monkeypatch.setattr(run_capabilities, "filter_available_names", lambda names, user_id: ["kept"])
    monkeypatch.setattr(execution_account, "current_local_user_id", lambda: "owner")
    monkeypatch.setattr(phase.prompt_config, "load_prompt_config", lambda: SimpleNamespace())
    request = AgentRequest(
        current_user_id="owner",
        user_agent=_Agent(skill_ids=["kept", "missing"]),
    )
    ticks = []

    async def run():
        loop_thread = threading.get_ident()
        await _run_watching_loop(
            phase.subagent_bindings(request, _api_scope=None, _elapsed=lambda: "", _log=LOG),
            ticks,
        )
        return loop_thread

    loop_thread = asyncio.run(run())
    assert threads and threads[0] != loop_thread
    # The loop kept serving other work for the whole download.
    assert len(ticks) >= 20, len(ticks)
    assert request.enabled_skill_ids == ["kept"]
    assert request.user_agent.skill_ids == ["kept"]


def test_desktop_default_skills_resolve_off_the_loop(monkeypatch):
    from core.llm.factory.selection import sticky_capabilities as phase

    threads = {}

    def ambient():
        threads["ambient"] = threading.get_ident()
        return ["a", "b"]

    def defaults(user_id, skill_ids):
        threads["defaults"] = threading.get_ident()
        return [s for s in skill_ids if s != "b"]

    monkeypatch.setattr(phase, "has_run_capabilities", lambda: True)
    monkeypatch.setattr(run_capabilities, "plugin_skill_defaults", defaults)
    monkeypatch.setattr(factory_capabilities, "effective_main_available_skills", ambient)
    request = AgentRequest(current_user_id="owner")

    async def run():
        await phase.sticky_capabilities(
            request,
            TurnInputs(),
            _elapsed=lambda: "",
            _eval_scope=None,
            _log=LOG,
            _mode_manual_invoke=True,
            _note_unavailable=lambda message: None,
            required=RequiredCapabilities(),
            sticky=StickyCapabilities(),
        )
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert request.enabled_skill_ids == ["a"]
    assert threads["ambient"] != loop_thread and threads["defaults"] != loop_thread


@pytest.mark.parametrize("required_kind", ["plugin", "skill", "connector"])
def test_ambient_defaults_for_explicit_selections_resolve_off_the_loop(monkeypatch, required_kind):
    from core.llm.factory.selection import sticky_capabilities as phase

    threads = []

    def record(result):
        def resolve():
            threads.append(threading.get_ident())
            return list(result)

        return resolve

    monkeypatch.setattr(phase, "has_run_capabilities", lambda: False)
    monkeypatch.setattr(factory_capabilities, "effective_main_available_skills", record(["ambient"]))
    monkeypatch.setattr(factory_capabilities, "default_mcp_ids", record(["catalog-mcp"]))
    required = RequiredCapabilities()
    if required_kind == "plugin":
        required.plugin_id, required.plugin_skill_ids, required.plugin_mcp_ids = "p", ["ps"], ["pm"]
    elif required_kind == "skill":
        required.skill_id = "picked"
    else:
        required.connector_ids = ["picked-mcp"]
    request = AgentRequest(current_user_id="owner")

    async def run():
        await phase.sticky_capabilities(
            request,
            TurnInputs(),
            _elapsed=lambda: "",
            _eval_scope=None,
            _log=LOG,
            _mode_manual_invoke=True,
            _note_unavailable=lambda message: None,
            required=required,
            sticky=StickyCapabilities(),
        )
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert threads and loop_thread not in threads
    expected = {
        "plugin": (["ambient", "ps"], ["catalog-mcp", "pm"]),
        "skill": (["ambient", "picked"], None),
        "connector": (None, ["catalog-mcp", "picked-mcp"]),
    }[required_kind]
    assert (request.enabled_skill_ids, request.enabled_mcp_ids) == expected


def test_frozen_project_settings_are_not_read_again(monkeypatch, memory_sessions):
    from core.db.models import Project, UserShadow
    from core.llm.runtime import project_environment
    from core.projects.constants import ENVIRONMENT_FIELDS
    from core.projects.environment.service import ProjectEnvironmentService

    with memory_sessions() as db:
        db.add(UserShadow(user_id="owner", username="Owner"))
        db.add(Project(project_id="p", name="P", kind="personal", owner_user_id="owner",
                       extra_data={"environment": {"mode": "custom", "skill_ids": ["s"]}}))
        db.commit()
    graph = {field: {} for field in ENVIRONMENT_FIELDS}
    graph["skill_ids"] = {"s": {}}
    monkeypatch.setattr(
        "core.projects.environment_resources.environment_resources", lambda db, user: graph
    )
    reads = []
    real_read = ProjectEnvironmentService.read
    monkeypatch.setattr(
        ProjectEnvironmentService, "read", lambda self, project: reads.append(1) or real_read(self, project)
    )
    context = {"project_id": "p"}
    first = project_environment._resolve(AgentRequest(current_user_id="owner", project_ctx=context))
    assert reads == [1] and first.skill_ids == frozenset({"s"})

    # A child run (plan step, sub-agent) of the same turn reuses the frozen settings.
    child = project_environment._resolve(AgentRequest(current_user_id="owner", project_ctx=context))
    assert reads == [1]
    assert child == first

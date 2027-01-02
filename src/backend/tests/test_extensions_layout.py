"""Distribution contracts for bundled extensions and platform agent defaults."""

import importlib.util
from pathlib import Path

from core.foundation.harness.registry import core_services


def test_builtin_agents_load_their_packaged_prompt(monkeypatch):
    from core.agent.prompt_pool.files import read_fs_parts
    from core.capabilities.agents.builtin import BUILTIN_SUBAGENTS, load_builtin_subagent_prompt

    monkeypatch.setattr(core_services.registration_state(), 'prompt_renderer', lambda *args: None)
    packaged = {part["part_id"]: part["content"].strip() for part in read_fs_parts("subagents")}
    assert packaged == {spec.role: load_builtin_subagent_prompt(spec) for spec in BUILTIN_SUBAGENTS}


def test_builtin_agent_prompt_still_prefers_active_database_version(monkeypatch):
    from core.capabilities.agents.builtin import get_builtin_subagent, load_builtin_subagent_prompt

    monkeypatch.setattr(core_services.registration_state(), 'prompt_renderer', lambda kind, role: "active " + role)
    assert load_builtin_subagent_prompt(get_builtin_subagent("builtin.worker")) == "active worker"


def test_mcp_registry_loads_new_package_and_old_module_is_absent():
    from extensions.mcp_servers.registry import SERVERS
    from extensions.paths import MCP_SERVERS_DIR

    for spec in SERVERS.values():
        module = importlib.util.find_spec("extensions.mcp_servers." + spec.package + ".server")
        assert module is not None
        assert Path(module.origin).is_relative_to(MCP_SERVERS_DIR)
    assert importlib.util.find_spec("mcp_servers") is None

"""Behavioral gates and native assembly order for contributed tools."""
from unittest.mock import Mock

import pytest
from core.foundation.harness.registry import NativeToolContext, install_tools
from core.foundation.harness.registry import extension_points
from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.tools.assembled import AssembledTools
from features import register_product_tools
from features.sites.tools import design_picker as design_picker_tool
from integrations.channels.tools import attachment as channel_attachment_tool


@pytest.fixture
def contributions(monkeypatch):
    monkeypatch.setattr(extension_points.registration_state(), 'tools', {})
    register_product_tools()
    register_product_tools()  # startup registration is idempotent


@pytest.mark.asyncio
@pytest.mark.parametrize("skills,channel,automation,interactive,expected", [
    ([], False, False, True, []),
    (["site-builder"], False, False, True, [("design", True)]),
    (["site-builder"], True, False, True, [("design", False), ("attachment", None)]),
    (["site-builder"], False, True, True, [("design", False)]),
    (["site-builder"], False, False, False, [("design", False)]),
    ([], True, False, True, [("attachment", None)]),
])
async def test_product_gates(contributions, monkeypatch, skills, channel, automation, interactive, expected):
    calls = []
    monkeypatch.setattr(design_picker_tool, "register_choose_design", lambda toolkit, **kw: calls.append(("design", kw["interactive"])))
    monkeypatch.setattr(channel_attachment_tool, "register_channel_attachment", lambda toolkit, **kw: calls.append(("attachment", None)))
    context = NativeToolContext(AgentRequest(automation_run=automation), interactive, channel, None, None, skills)
    for stage in ("after_sandbox", "after_image", "after_workflow"):
        await install_tools(stage, object(), context)
    assert calls == expected


def test_headless_host_composes_tools_without_asgi():
    import subprocess
    import sys
    script = 'import asyncio\nimport sys\nfrom unittest.mock import patch\nfrom features import register_product_tools\nfrom core.foundation.harness.registry import NativeToolContext, install_tools\nfrom core.agent.assembly.request import AgentRequest\nfrom core.agent.assembly.tools.definitions import ToolAssembly\n\nassert "api.app" not in sys.modules\nregister_product_tools()\nregister_product_tools()\n\nasync def main():\n    toolkit = ToolAssembly()\n    context = NativeToolContext(AgentRequest(chat_id="test", current_user_id="test"), True, True, None, None, ["site-builder"])\n    for stage in ("after_sandbox", "after_image", "after_workflow"):\n        await install_tools(stage, toolkit, context)\n    names = [tool.name for tool in list(toolkit)]\n    assert names == ["choose_design", "channel_read_attachment"], names\n    assert "api.app" not in sys.modules\n    print("headless tool composition passed", names)\n\nasyncio.run(main())\n'
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.asyncio
@pytest.mark.parametrize("disabled,turbo,expected", [(False, False, ["after_sandbox", "after_image", "after_workflow"]), (True, False, []), (False, True, [])])
async def test_native_assembly_gates_and_order(monkeypatch, disabled, turbo, expected):
    import importlib
    native = importlib.import_module("core.agent.assembly.tools.native")
    for name in vars(native):
        if name.startswith("register_"):
            monkeypatch.setattr(native, name, Mock())
    monkeypatch.setattr(native, "code_capability_enabled", lambda: False)
    import core.models.vision
    monkeypatch.setattr(core.models.vision, "resolve_vision_mode", lambda value: "none")
    stages = []
    async def install(stage, toolkit, context):
        stages.append(stage)
    monkeypatch.setattr(native, "install_tools", install)
    await native.native_tools(AgentRequest(disable_tools=disabled, turbo_mode=turbo),
        AssemblyScope(), CapabilitySelection(), AssembledTools(loader=Mock(), interactive=True))
    assert stages == expected

"""用户自选的权限档（逐项确认 / 替我批准 / 完全放开）如何影响工具确认。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from core.workspace.sandbox.constants import (
    APPROVAL_ASK,
    APPROVAL_AUTO,
    APPROVAL_FULL,
    OP_DELETE,
    OP_WRITE,
    READ,
    WRITE,
)
from core.workspace.sandbox.permissions.approval import normalize_approval_mode
from core.workspace.sandbox.permissions.tool_specs import local_path_tool
from core.workspace.sandbox.providers.opensandbox.execd import joined_output
from tests.llm.conftest import make_permission_service, make_tool_call

_tool_call = make_tool_call


def _service(mode: str, **runtime):
    write = local_path_tool("file_path", WRITE, tool_name="Write", myspace_op=OP_WRITE)
    delete = local_path_tool("path", WRITE, tool_name="space_delete", myspace_op=OP_DELETE)
    return make_permission_service(
        ("Write", write),
        ("space_delete", delete),
        ("Read", local_path_tool("file_path", READ, tool_name="Read")),
        source="native",
        approval_mode=mode,
        **runtime,
    )


_WRITE = ("Write", {"file_path": "/myspace/a.txt", "content": "x"})
_DELETE = ("space_delete", {"path": "/myspace/a.txt"})


def test_unknown_and_legacy_presets_fall_back_to_asking():
    for raw in (None, "yolo", "standard", "readonly"):
        assert normalize_approval_mode(raw) == APPROVAL_ASK
    assert normalize_approval_mode(" FULL ") == APPROVAL_FULL


@pytest.mark.parametrize(
    "mode,runtime,call,asks",
    [
        (APPROVAL_ASK, {}, _WRITE, OP_WRITE),
        (APPROVAL_AUTO, {}, _WRITE, None),
        (APPROVAL_AUTO, {}, _DELETE, OP_DELETE),
        (APPROVAL_FULL, {}, _DELETE, None),
        # A trusted unattended run ignores the chat preset.
        (APPROVAL_ASK, {"approval_available": False, "default_allow": True}, _DELETE, None),
    ],
)
async def test_preset_decides_which_operations_ask(monkeypatch, mode, runtime, call, asks):
    gate = AsyncMock(return_value={"status": "blocked", "error": "等确认"})
    monkeypatch.setattr("core.agent.interaction.confirmation.gate", gate)
    outcome = await _service(mode, **runtime).authorize(make_tool_call(*call))
    assert outcome.proceed is (asks is None) and (outcome.ticket is None) is bool(asks)
    assert [asked.kwargs["op"] for asked in gate.await_args_list] == ([asks] if asks else [])


@pytest.mark.parametrize(
    "chunks,joined",
    [
        (["AAA", "BBB"], "AAA\nBBB\n"),
        (["AAA\n", "BBB\n"], "AAA\nBBB\n"),
        ([], ""),
        (["A", "\n", "\n", "B"], "A\n\n\nB\n"),  # composes with the upstream blank-line fix
    ],
)
def test_sandbox_stdout_keeps_its_line_breaks(chunks, joined):
    assert (
        joined_output(
            SimpleNamespace(
                logs=SimpleNamespace(stdout=[SimpleNamespace(text=text) for text in chunks])
            ),
            "stdout",
        )
        == joined
    )

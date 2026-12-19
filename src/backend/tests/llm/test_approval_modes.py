"""用户自选的权限档（逐项确认 / 替我批准 / 完全放开）如何影响工具确认。"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from core.sandbox.constants import (
    APPROVAL_ASK,
    APPROVAL_AUTO,
    APPROVAL_FULL,
    DANGER_REASON_PREFIX,
    DELETE,
    OP_DELETE,
    OP_WRITE,
    READ,
    WRITE,
)
from core.sandbox.permissions.approval import normalize_approval_mode
from core.sandbox.permissions.models import danger_categories
from core.sandbox.permissions.tool_specs import local_path_tool
from core.sandbox.providers.opensandbox.runtime import _join_logs
from tests.llm.conftest import make_permission_service, make_tool_call

_tool_call = make_tool_call


def _service(mode: str):
    return make_permission_service(
        ("Write", local_path_tool("file_path", WRITE, tool_name="Write", myspace_op=OP_WRITE)),
        ("space_delete", local_path_tool("path", WRITE, tool_name="space_delete", myspace_op=OP_DELETE)),
        ("Read", local_path_tool("file_path", READ, tool_name="Read")),
        source="native",
        approval_mode=mode,
    )


def test_unknown_and_legacy_presets_fall_back_to_asking():
    for raw in (None, "yolo", "standard", "readonly"):
        assert normalize_approval_mode(raw) == APPROVAL_ASK
    assert normalize_approval_mode(" FULL ") == APPROVAL_FULL


def test_danger_categories_are_recovered_from_verdict_reasons():
    assert danger_categories([f"{DANGER_REASON_PREFIX}{DELETE}", "write intent: /tmp/x"]) == {DELETE}
    assert danger_categories(["workspace write intent"]) == set()


@pytest.mark.asyncio
async def test_ask_preset_still_confirms_an_ordinary_write():
    gate = AsyncMock(return_value={"status": "blocked", "error": "等确认"})
    with patch("core.llm.tools.confirmation.gate", gate):
        outcome = await _service(APPROVAL_ASK).authorize(make_tool_call("Write", {"file_path": "/myspace/a.txt", "content": "x"}, call_id="tc-1"))
    gate.assert_awaited_once()
    assert outcome.proceed is False


@pytest.mark.asyncio
async def test_approve_for_me_passes_writes_but_still_asks_before_deleting():
    gate = AsyncMock(return_value={"status": "blocked", "error": "等确认"})
    with patch("core.llm.tools.confirmation.gate", gate):
        service = _service(APPROVAL_AUTO)
        written = await service.authorize(make_tool_call("Write", {"file_path": "/myspace/a.txt", "content": "x"}, call_id="tc-1"))
        deleted = await service.authorize(make_tool_call("space_delete", {"path": "/myspace/a.txt"}, call_id="tc-1"))
    assert written.proceed is True and written.ticket is not None
    gate.assert_awaited_once()
    assert gate.await_args.kwargs["op"] == OP_DELETE and deleted.proceed is False


@pytest.mark.asyncio
async def test_full_access_never_asks_even_to_delete():
    gate = AsyncMock()
    with patch("core.llm.tools.confirmation.gate", gate):
        outcome = await _service(APPROVAL_FULL).authorize(make_tool_call("space_delete", {"path": "/myspace/a.txt"}, call_id="tc-1"))
    gate.assert_not_awaited()
    assert outcome.proceed is True


@pytest.mark.asyncio
async def test_trusted_unattended_runs_ignore_the_chat_preset():
    service = make_permission_service(
        ("space_delete", local_path_tool("path", WRITE, tool_name="space_delete", myspace_op=OP_DELETE)),
        source="native",
        interactive=True,
        approval_available=False,
        default_allow=True,
        approval_mode=APPROVAL_ASK,
    )
    assert (await service.authorize(make_tool_call("space_delete", {"path": "/myspace/a.txt"}, call_id="tc-1"))).proceed is True


class _StreamItem:
    def __init__(self, text):
        self.text = text


def test_sandbox_stdout_keeps_its_line_breaks():
    assert _join_logs([_StreamItem("AAA"), _StreamItem("BBB")]) == "AAA\nBBB\n"
    assert _join_logs([_StreamItem("AAA\n"), _StreamItem("BBB\n")]) == "AAA\nBBB\n"
    assert _join_logs([]) == ""


def test_join_composes_exactly_with_the_upstream_blank_line_fix():
    items = [_StreamItem("A"), _StreamItem("\n"), _StreamItem("\n"), _StreamItem("B")]
    assert _join_logs(items) == "A\n\n\nB\n"

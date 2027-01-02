"""Edit/Write trust the model like pi's coding agent: no Read precondition, lenient matching."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.tools.workspace_access import WorkspaceAccess
from core.agent.tools.files.edit_tool import register_edit
from core.agent.tools.files.read_tool import register_read
from core.agent.tools.files.write_tool import register_write
from core.agent.tools.files.text_match import EditMatchError, apply_edit

PATH = "/workspace/demo.py"
NAME = "demo.py"
BIG = "".join(f"line {i}\n" for i in range(1, 2501)).encode()


class _Sandbox:
    name = "fake"

    def __init__(self):
        self.files: dict[str, bytes] = {}

    async def get_file(self, session, path, user_id=None):
        from core.workspace.sandbox import SandboxError

        name = Path(path).name  # the physical directory depends on the host's workspace mapping
        if name not in self.files:
            raise SandboxError("not found")
        await asyncio.sleep(0)  # let a concurrent call interleave if nothing serializes them
        return self.files[name]

    async def put_file(self, session, path, data, user_id=None):
        self.files[Path(path).name] = data


@pytest.fixture
def tools(monkeypatch):
    sandbox = _Sandbox()
    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: sandbox)
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)

    async def _bash(*args, **kwargs):
        return 0, "", ""

    monkeypatch.setattr("core.agent.tools.workspace_access.sandbox_exec_bash", _bash)
    collector = ToolAssembly()
    common = dict(chat_id="c1", user_id="u1")
    register_read(collector, WorkspaceAccess(**common))
    register_edit(collector, WorkspaceAccess(**common))
    register_write(collector, WorkspaceAccess(**common))
    funcs = {tool.name: tool._func for tool in collector}

    async def call(name, **kwargs):
        block = (await funcs[name](**kwargs)).content[0]
        return json.loads(block["text"] if isinstance(block, dict) else block.text)

    return sandbox, call


async def test_edit_needs_no_read_or_only_a_partial_one(tools):
    sandbox, call = tools
    sandbox.files[NAME] = BIG
    first = await call("Edit", file_path=PATH, old_string="line 12\n", new_string="LINE 12\n")
    assert first["ok"] is True and first["fuzzy_match"] is False
    read = await call("Read", file_path=PATH, offset=2400, limit=10)
    assert read["start_line"] == 2400
    assert (await call("Edit", file_path=PATH, old_string="line 2405\n", new_string="X\n"))["ok"]
    assert sandbox.files[NAME] == BIG.replace(b"line 12\n", b"LINE 12\n").replace(
        b"line 2405\n", b"X\n"
    )


async def test_write_overwrites_an_unread_existing_file(tools):
    sandbox, call = tools
    sandbox.files[NAME] = b"old\n"
    result = await call("Write", file_path=PATH, content="new\n")
    assert result["ok"] is True and result["type"] == "update"
    assert "-old" in result["diff"] and "+new" in result["diff"]
    assert sandbox.files[NAME] == b"new\n"


async def test_edit_still_rejects_missing_and_ambiguous_text(tools):
    sandbox, call = tools
    sandbox.files[NAME] = b"a = 1\na = 1\n"
    missing = await call("Edit", file_path=PATH, old_string="b = 2", new_string="b = 3")
    assert "找不到" in missing["error"]
    ambiguous = await call("Edit", file_path=PATH, old_string="a = 1", new_string="a = 2")
    assert "出现 2 次" in ambiguous["error"]
    assert sandbox.files[NAME] == b"a = 1\na = 1\n"


async def test_concurrent_edits_on_one_file_are_serialized(tools):
    sandbox, call = tools
    sandbox.files[NAME] = BIG
    first, second = await asyncio.gather(
        call("Edit", file_path=PATH, old_string="line 3\n", new_string="THREE\n"),
        call("Edit", file_path=PATH, old_string="line 7\n", new_string="SEVEN\n"),
    )
    assert first["ok"] and second["ok"]
    assert b"THREE\n" in sandbox.files[NAME] and b"SEVEN\n" in sandbox.files[NAME]


@pytest.mark.parametrize(
    "raw,old,new,expected",
    [
        (
            "keep  \nprint(“hi”)   \ntail\t\n",
            'print("hi")',
            'print("bye")',
            'keep  \nprint("bye")\ntail\t\n',
        ),
        ("\ufeffone\r\ntwo\r\nthree\r\n", "two\n", "2\n", "\ufeffone\r\n2\r\nthree\r\n"),
    ],
    ids=["fuzzy-quotes-and-trailing-space", "crlf-and-bom"],
)
def test_only_the_touched_lines_are_rewritten(raw, old, new, expected):
    assert apply_edit(raw, old, new).new_raw == expected


def test_replace_all_and_no_op_edits():
    assert apply_edit("x x x", "x", "y", replace_all=True).new_raw == "y y y"
    with pytest.raises(EditMatchError):
        apply_edit("a’b", "a'b", "a’b")

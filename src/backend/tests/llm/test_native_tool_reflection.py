"""Native tool schemas come from code, so they are reflected once per code, not per turn."""

from __future__ import annotations

import inspect
from typing import Literal, Optional

from agentscope.tool import FunctionTool
from agentscope.tool import _adapters

from core.agent.assembly.tools import definitions
from core.agent.assembly.tools.definitions import function_tool


def _register(chat_id: str, doc_prefix: str = ""):  # noqa: ANN202
    """A per-turn closure, built the way every register_* helper builds its tool."""

    async def Lookup(path: str, mode: Literal["a", "b"] = "a", limit: Optional[int] = None) -> str:
        """Look a path up.

        Args:
            path: Where to look.
            mode: How to look.
            limit: Max rows.
        """
        return f"{chat_id}:{path}"

    if doc_prefix:
        # Text after ``Args:`` belongs to that section, so per-turn wording goes in front.
        Lookup.__doc__ = doc_prefix + inspect.getdoc(Lookup)
    return Lookup


def test_closures_of_one_definition_share_one_reflection(monkeypatch):
    definitions._reflected.cache_clear()
    calls = []
    real = _adapters._extract_input_schema
    monkeypatch.setattr(_adapters, "_extract_input_schema", lambda f: calls.append(f) or real(f))

    first = function_tool(_register("chat-1"))
    second = function_tool(_register("chat-2"))

    assert len(calls) == 1
    reference = FunctionTool(_register("chat-3"))
    assert first.description == second.description == reference.description
    assert first.input_schema == second.input_schema == reference.input_schema
    # Each tool owns its copy and still runs its own closure.
    assert first.input_schema is not second.input_schema
    first.input_schema["properties"].clear()
    assert function_tool(_register("chat-4")).input_schema == reference.input_schema


def test_rewritten_docstrings_and_description_overrides_are_separate_entries():
    definitions._reflected.cache_clear()
    plain = function_tool(_register("c"))
    rewritten = function_tool(_register("c", "Scoped to project alpha.\n\n"))
    overridden = function_tool(_register("c"), description="Custom words.")

    assert "project alpha" in rewritten.description
    assert "project alpha" not in plain.description
    assert rewritten.input_schema == plain.input_schema
    assert overridden.description == "Custom words."
    assert overridden.input_schema == plain.input_schema


def test_memo_does_not_keep_the_turns_closure_alive():
    import gc
    import weakref

    definitions._reflected.cache_clear()
    func = _register("chat-x")
    ref = weakref.ref(func)
    function_tool(func)
    del func
    gc.collect()
    assert ref() is None

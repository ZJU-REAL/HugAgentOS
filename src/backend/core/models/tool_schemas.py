"""Model-facing tool schemas of one frozen execution surface, and their wire forms.

The toolkit freezes its tool surface once per generation and hands every model request
of that generation the same :class:`FrozenToolSchemas` value. Anything a provider derives
purely from those schemas (the slimmed wire form, its size for logging) is therefore
computed once and remembered on the value itself: a new generation is a new value, so
the memo can never outlive the surface it was derived from.

The value is shared, so it is read-only by contract. Every derivation below works on
copies; the tests pin that the provider formatters leave the shared list untouched.
"""

from __future__ import annotations

import copy
import inspect
import json
from typing import Any, Callable, Hashable, Iterable, TypeVar

_T = TypeVar("_T")


class FrozenToolSchemas(list):
    """The tool schemas of one surface generation, shared by all of its model requests."""

    __slots__ = ("_derived",)

    def __init__(self, schemas: Iterable[dict] = ()) -> None:
        super().__init__(schemas)
        self._derived: dict[Hashable, Any] = {}


def derived(tools: Any, key: Hashable, build: Callable[[], _T]) -> _T:
    """``build()`` once per frozen surface value; every call for other inputs."""
    if not isinstance(tools, FrozenToolSchemas):
        return build()
    memo = tools._derived
    if key not in memo:
        memo[key] = build()
    return memo[key]


def _collapse_nullable(node: Any) -> Any:
    """Rewrite ``anyOf: [T, {"type": "null"}]`` in place as plain ``T``.

    Pydantic renders every ``Optional[str] = None`` parameter that way, which
    costs roughly 45 characters per optional field while saying nothing the
    sibling ``default: null`` doesn't already say. Across a 64-tool surface
    that is real prefill on every request and every ReAct round.
    """
    if isinstance(node, dict):
        variants = node.get("anyOf")
        if isinstance(variants, list) and len(variants) == 2 and {"type": "null"} in variants:
            other = next((v for v in variants if v != {"type": "null"}), None)
            if isinstance(other, dict):
                node.pop("anyOf")
                for key, value in other.items():
                    node.setdefault(key, value)
        for value in list(node.values()):
            _collapse_nullable(value)
    elif isinstance(node, list):
        for value in node:
            _collapse_nullable(value)
    return node


def slim_tool_schemas(tools: list[dict]) -> list[dict]:
    """Strip prefill-only waste from tool schemas without changing their meaning.

    Two transforms, both purely syntactic:
      * nullable unions collapsed (see :func:`_collapse_nullable`);
      * descriptions run through ``inspect.cleandoc``, which drops the uniform
        indentation every Python docstring inherits from its ``def`` body while
        preserving relative indentation inside examples.

    Measured on this deployment's 64-tool surface: 28,049 → 26,888 prompt
    tokens (-4.1%), paid back on every round of every run. The model sees the
    same names, types, constraints and prose.

    Both OpenAI tool shapes are accepted: chat completions nests the schema under
    ``function``, Responses puts the same keys on the tool itself. The input is
    never modified.
    """
    slimmed = _collapse_nullable(copy.deepcopy(tools))
    for tool in slimmed:
        fn = tool.get("function")
        if not isinstance(fn, dict):
            fn = tool
        if isinstance(fn.get("description"), str):
            fn["description"] = inspect.cleandoc(fn["description"])
        props = (fn.get("parameters") or {}).get("properties")
        if isinstance(props, dict):
            for prop in props.values():
                if isinstance(prop, dict) and isinstance(prop.get("description"), str):
                    prop["description"] = inspect.cleandoc(prop["description"])
    return slimmed


def _slimmed(formatted: list[dict] | None) -> list[dict] | None:
    return slim_tool_schemas(formatted) if formatted else formatted


def _wire_key(model: Any, tool_choice: Any) -> tuple[Hashable, ...]:
    allowed = getattr(tool_choice, "tools", None)
    return (type(model), tuple(allowed) if allowed else None)


def wire_tools(model: Any, tools: Any, tool_choice: Any) -> tuple[list[dict] | None, Any]:
    """``model._format_tools(tools, tool_choice)`` with the tools in their slimmed wire form.

    The formatted tools are a pure function of the surface, the model class and the
    tool-choice filter, so on a frozen surface they are formatted and slimmed once
    under that key. The tool choice does not depend on the tools; it is validated
    against the surface and formatted on every call.
    """
    if not isinstance(tools, FrozenToolSchemas):
        formatted, formatted_choice = model._format_tools(tools, tool_choice)
        return _slimmed(formatted), formatted_choice
    if tool_choice and tools:
        model._validate_tool_choice(tool_choice, tools)
    formatted = derived(
        tools,
        ("wire", *_wire_key(model, tool_choice)),
        lambda: _slimmed(model._format_tools(tools, tool_choice)[0]),
    )
    return formatted, (model._format_tools(None, tool_choice)[1] if tool_choice else None)


def wire_tool_chars(model: Any, tools: Any, tool_choice: Any, wire: list[dict]) -> int:
    """Serialized size of the wire tools :func:`wire_tools` returned, for request logs."""
    return derived(
        tools,
        ("chars", *_wire_key(model, tool_choice)),
        lambda: len(json.dumps(wire, ensure_ascii=False)),
    )


__all__ = [
    "FrozenToolSchemas",
    "derived",
    "slim_tool_schemas",
    "wire_tool_chars",
    "wire_tools",
]

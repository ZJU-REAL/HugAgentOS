"""Native tool values and their domain policy declarations during assembly."""

import copy
from functools import lru_cache
from types import FunctionType

from agentscope.tool import FunctionTool, ToolBase
from agentscope.permission import PermissionBehavior, PermissionDecision
from core.workspace.sandbox.permissions.tool_specs import builtin_tool_permission


class ToolAssembly(list[ToolBase]):
    def __init__(self):
        super().__init__()
        self.skill_loaders = []
        self.client_permission_specs = {}
        # A profile agent's load_plugin holder (AgentProfile.register_tools sets it); the factory
        # completes it with the live toolkit as it does the chat path's own.
        self.plugin_runtime = None

    @property
    def permission_specs(self):
        from extensions.mcp_servers.registry import SERVERS

        specs = {}
        for server in SERVERS.values():
            specs.update(server.permission_specs())
        for name, spec in self.client_permission_specs.items():
            if name in specs and specs[name].key != spec.key:
                raise ValueError("Client tool conflicts with a registered tool")
            specs[name] = spec
        for tool in self:
            spec = getattr(tool, "dispatch_spec", None) or builtin_tool_permission(tool.name)
            if spec is not None:
                previous = specs.get(tool.name)
                if previous is not None and previous.key != spec.key:
                    raise ValueError(f"Conflicting permission declaration for {tool.name!r}")
                specs[tool.name] = spec
        return specs


# Distinct (code, docstring, description) reflections kept. Code objects alone
# are bounded, but several tools rewrite ``__doc__`` per turn with run-specific
# text (scope hints, sandbox instructions), so the key set grows with traffic
# and needs a bound. Sized well above the native tool count times their usual
# docstring variants, so steady-state assembly never misses.
_REFLECTION_CACHE_SIZE = 512


def _reflection_key(func, description):
    """Everything AgentScope's signature/docstring reflection reads, or None.

    Tools are closures re-created on every assembly, but their schema depends only
    on code, docstring (several tools rewrite ``__doc__`` per turn), defaults and
    annotations, never on captured values. Anything unhashable is not cached.
    """
    # ``inspect.signature`` follows these instead of the function's own code.
    if (
        not isinstance(func, FunctionType)
        or hasattr(func, "__wrapped__")
        or hasattr(func, "__signature__")
    ):
        return None
    key = (
        func.__module__,
        func.__code__,
        func.__doc__,
        description,
        func.__defaults__,
        tuple(sorted((func.__kwdefaults__ or {}).items())),
        tuple(func.__annotations__.items()),
    )
    try:
        hash(key)
    except TypeError:
        return None
    return key


class _Keyed:
    """Hashes and compares by reflection key only; carries the function for a miss."""

    __slots__ = ("key", "func", "description")

    def __init__(self, key, func, description):
        self.key, self.func, self.description = key, func, description

    def __hash__(self):
        return hash(self.key)

    def __eq__(self, other):
        return isinstance(other, _Keyed) and other.key == self.key


@lru_cache(maxsize=_REFLECTION_CACHE_SIZE)
def _reflected(keyed):
    probe = FunctionTool(keyed.func, description=keyed.description)
    return probe.description, probe.input_schema


def _reflect(func, key, description):
    """(description, input_schema) as AgentScope derives them, once per key."""
    keyed = _Keyed(key, func, description)
    try:
        return _reflected(keyed)
    finally:
        # A miss stores this very object as the cache key; never let it pin the
        # closure (and the run state it captures) beyond this call.
        keyed.func = None


def function_tool(func, *, description=None, dispatch_spec=None):
    key = _reflection_key(func, description)
    input_schema = None
    if key is not None:
        description, input_schema = _reflect(func, key, description)
        # Each tool gets its own copy, so no consumer can alter the memo.
        input_schema = copy.deepcopy(input_schema)
    tool = FunctionTool(
        func,
        description=description,
        input_schema=input_schema,
        is_concurrency_safe=False,
        permission=PermissionDecision(
            behavior=PermissionBehavior.ALLOW, message="Subject to the run's execution policy"
        ),
    )
    tool.dispatch_spec = dispatch_spec
    return tool

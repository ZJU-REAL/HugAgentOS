"""Frozen capability authorization and authorized revisions, supplied by the execution host."""
from __future__ import annotations
import hashlib
import json
from core.foundation.harness.capability_errors import IntegrityFailed, ViewUnavailable
from core.foundation.harness.registry.slots import SingleSlot

_slot = SingleSlot(
    "provider",
    error="Execution host capability runtime is not registered",
    error_type=ViewUnavailable,
)
register_capability_runtime = _slot.register
require_runtime = _slot.require


def get(run_id: str, scope_id: str = ""):
    return require_runtime().get(run_id, scope_id=scope_id)


def validate(run, *, user_id=None, execution_plane="local", only_skill=None):
    return require_runtime().validate(run, user_id=user_id, execution_plane=execution_plane, only_skill=only_skill)


def validate_activation(run, nodes, *, available_mcp=()):
    return require_runtime().validate_activation(run, nodes, available_mcp=available_mcp)


require_root_tool_scope = _slot.forward("require_root_tool_scope")


def pin_agent_definition(run_id, user_id, agent, *, scope_id=""):
    return require_runtime().pin_agent_definition(run_id, user_id, agent, scope_id=scope_id)


def view_for_execution(run_id, user_id, *, scope_id=""):
    return require_runtime().view_for_execution(run_id, user_id, scope_id=scope_id)


def child_scope(parent_scope, kind, *identities):
    if not kind or not identities or any(not str(value or "").strip() for value in identities):
        raise IntegrityFailed("capability scope requires durable invocation identities")
    material = json.dumps([str(parent_scope or ""), str(kind), *map(str, identities)], separators=(",", ":"))
    return "s_" + hashlib.sha256(material.encode()).hexdigest()


# Authorized revision snapshots of cloud capabilities.
_revisions = SingleSlot("provider", error="Capability revision service is not registered")
register_capability_revisions = _revisions.register
capability_revisions = _revisions.require

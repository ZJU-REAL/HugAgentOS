"""Platform-owned default sub-agent definitions."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Mapping, Optional

from core.capabilities.constants import BUILTIN_AGENT_PREFIX
from core.harness.registry.model_services import render_prompt_part
from extensions.paths import DEFAULT_AGENTS_DIR

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BuiltinSubagentSpec:
    role: str
    name: str
    description: str
    shared_context: bool
    max_iters: int
    sort_order: int = 0

    @property
    def agent_id(self) -> str:
        return f"{BUILTIN_AGENT_PREFIX}{self.role}"


def _load_builtin_subagents() -> tuple[BuiltinSubagentSpec, ...]:
    specs = []
    for manifest in sorted(DEFAULT_AGENTS_DIR.glob("*/agent.json")):
        spec = BuiltinSubagentSpec(**json.loads(manifest.read_text(encoding="utf-8")))
        if spec.role != manifest.parent.name:
            raise ValueError(f"builtin agent role does not match its directory: {manifest}")
        specs.append(spec)
    if not specs or len({spec.agent_id for spec in specs}) != len(specs):
        raise ValueError("builtin agent definitions are missing or duplicated")
    return tuple(sorted(specs, key=lambda spec: spec.sort_order))


BUILTIN_SUBAGENTS = _load_builtin_subagents()
_BUILTIN_BY_ID = {spec.agent_id: spec for spec in BUILTIN_SUBAGENTS}


def get_builtin_subagent(agent_id: str) -> Optional[BuiltinSubagentSpec]:
    return _BUILTIN_BY_ID.get(str(agent_id or ""))


def effective_builtin_capabilities(
    spec: BuiltinSubagentSpec, parent_runtime: Optional[Mapping[str, Any]] = None,
) -> Dict[str, List[str]]:
    runtime = parent_runtime or {}
    return {
        "mcp_server_ids": list(v) if isinstance(v := runtime.get("enabled_mcp_ids"), list) else [],
        "skill_ids": list(v) if isinstance(v := runtime.get("enabled_skill_ids"), list) else [],
        "kb_ids": list(v) if isinstance(v := runtime.get("enabled_kb_ids"), list) else [],
    }


def list_builtin_subagents(
    parent_runtime: Optional[Mapping[str, Any]] = None,
    *,
    disabled_agent_ids: Iterable[str] = (),
    include_prompt: bool = False,
) -> List[Dict[str, Any]]:
    disabled_ids = {str(agent_id) for agent_id in disabled_agent_ids}
    runtime = parent_runtime or {}
    items: List[Dict[str, Any]] = []
    for sort_order, spec in enumerate(BUILTIN_SUBAGENTS):
        caps = effective_builtin_capabilities(spec, parent_runtime)
        items.append({
            "agent_id": spec.agent_id, "name": spec.name, "avatar": None,
            "description": spec.description,
            "system_prompt": load_builtin_subagent_prompt(spec) if include_prompt else "",
            "welcome_message": "", "suggested_questions": [],
            "is_enabled": spec.agent_id not in disabled_ids,
            "owner_type": "builtin", "user_id": None,
            "mcp_server_ids": caps["mcp_server_ids"], "skill_ids": caps["skill_ids"],
            "kb_ids": caps["kb_ids"], "plugin_ids": [],
            "model_provider_id": None, "temperature": None, "max_tokens": None,
            "max_iters": spec.max_iters, "timeout": 120, "sort_order": sort_order,
            "ontology_tags": [], "version": "builtin", "change_history": [],
            "created_at": None, "updated_at": None, "created_by": None,
            "extra_config": {
                "builtin_role": spec.role,
                "shared_context": spec.shared_context,
                "context_policy": "inherit_parent" if spec.shared_context else "independent_brief",
                "sandbox_tools_enabled": bool(runtime.get("sandbox_tools_enabled", False)),
                "code_capability_enabled": bool(runtime.get("code_capability_enabled", False)),
            },
        })
    return items


def merge_builtin_subagents(
    user_agents: Optional[List[Dict[str, Any]]],
    parent_runtime: Optional[Mapping[str, Any]] = None,
    *,
    disabled_agent_ids: Iterable[str] = (),
    include_disabled: bool = False,
    include_prompt: bool = False,
) -> List[Dict[str, Any]]:
    builtins = list_builtin_subagents(parent_runtime, disabled_agent_ids=disabled_agent_ids, include_prompt=include_prompt)
    if not include_disabled:
        builtins = [item for item in builtins if item["is_enabled"]]
    return builtins + [item for item in (user_agents or []) if str(item.get("agent_id") or "") not in _BUILTIN_BY_ID]


def refresh_builtin_subagents(
    visible_agents: Optional[List[Dict[str, Any]]], parent_runtime: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    refreshed = {item["agent_id"]: item for item in list_builtin_subagents(parent_runtime)}
    return [refreshed.get(str(item.get("agent_id") or ""), item) for item in (visible_agents or [])]


def load_builtin_subagent_prompt(spec: BuiltinSubagentSpec) -> str:
    try:
        if prompt := render_prompt_part("subagents", spec.role):
            return prompt
    except Exception:
        logger.debug("failed to load active builtin subagent prompt", exc_info=True)
    path = DEFAULT_AGENTS_DIR / spec.role / "system.md"
    if not path.is_file():
        raise RuntimeError(f"missing builtin subagent prompt: {path}")
    return path.read_text(encoding="utf-8").strip()


def build_builtin_runtime_profile(
    spec: BuiltinSubagentSpec, parent_runtime: Optional[Mapping[str, Any]] = None,
) -> Any:
    caps = effective_builtin_capabilities(spec, parent_runtime)
    return SimpleNamespace(
        agent_id=spec.agent_id, name=spec.name, system_prompt=load_builtin_subagent_prompt(spec),
        mcp_server_ids=caps["mcp_server_ids"], skill_ids=caps["skill_ids"], kb_ids=caps["kb_ids"],
        plugin_ids=[], model_provider_id=None, temperature=None, max_tokens=None, timeout=None,
        max_iters=spec.max_iters,
        extra_config={
            "builtin_role": spec.role,
            "shared_context": spec.shared_context,
            "context_policy": "inherit_parent" if spec.shared_context else "independent_brief",
        },
    )

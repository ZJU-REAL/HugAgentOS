"""Run-scoped overrides: draft skills and prompts for one run, and shadow-run switches.

A correction proposal is tried by running the original question again with the draft in
place of the live skill or prompt. Only that run may see the draft, so the overrides live
in a ``ContextVar``: everything the run does on its own task, on tasks it spawns and in
worker threads (``asyncio.to_thread``, anyio) inherits it, while other runs in the same
process never see it.

Consumers:

- ``core.capabilities.skills.loading.loader_factory.get_skill_loader`` returns a loader that serves
  draft SKILL.md and files for overridden skill ids;
- ``core.agent.tools.reading.skill_tool`` serves a draft file when the model reads an overridden skill;
- ``core.agent.prompt_pool.versions.get_active_version`` returns the draft prompt version of a kind;
- ``core.agent.assembly.construction.middleware_stack`` registers ``tool_hooks`` (the shadow
  tool policy), skips the durable tool ledger when ``durable_tools`` is off and answers
  every confirmation when ``approve_all`` is on;
- ``core.agent.tools.sandbox.bash_tool`` runs commands to their end when ``record_logs`` is off:
  the command records belong to a chat;
- ``core.foundation.observability.log_writer`` writes no call logs when ``record_logs`` is off;
- ``core.agent.subagents.dispatch`` starts sub-agents in ``child_context()``.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class RunOverrides:
    #: skill_id -> object with ``skill_content`` and ``extra_files``.
    skills: Mapping[str, Any] = field(default_factory=dict)
    #: prompt kind -> draft version: ``{"parts": [...], "name"?: str}`` (prompt pool shape).
    prompts: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    #: Called with the run's final toolkit during agent assembly; returns hook specs.
    tool_hooks: Optional[Callable[[Any], Iterable[Any]]] = None
    #: False for shadow runs: no tool-effect ledger (the run has no durable row).
    durable_tools: bool = True
    #: False for shadow runs: no tool / skill / sub-agent call logs.
    record_logs: bool = True
    #: True for a shadow run that does the task again: nobody is there to confirm an
    #: operation, so every one is allowed, as in a scheduled task.
    approve_all: bool = False
    token: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    #: Per-run state owned by consumers (e.g. the draft skill loader).
    cache: dict = field(default_factory=dict)


_CURRENT: ContextVar[Optional[RunOverrides]] = ContextVar("run_overrides", default=None)


def current() -> Optional[RunOverrides]:
    return _CURRENT.get()


@contextmanager
def use_run_overrides(overrides: RunOverrides) -> Iterator[RunOverrides]:
    token = _CURRENT.set(overrides)
    try:
        yield overrides
    finally:
        _CURRENT.reset(token)


def child_context() -> Context:
    """An empty context for a sub-agent's task that still carries this run's overrides.

    Without them a shadow run's sub-agent would use the live skills and write call logs.
    """
    context = Context()
    overrides = _CURRENT.get()
    if overrides is not None:
        context.run(_CURRENT.set, overrides)
    return context


def skill_override(skill_id: str) -> Optional[Any]:
    overrides = _CURRENT.get()
    if overrides is None or not skill_id:
        return None
    return overrides.skills.get(skill_id)


def prompt_override(kind: str) -> Optional[dict]:
    """The draft prompt version for ``kind`` in the shape of a prompt pool version."""
    overrides = _CURRENT.get()
    if overrides is None:
        return None
    draft = overrides.prompts.get(kind)
    if draft is None:
        return None
    parts = list(draft.get("parts") or [])
    digest = hashlib.sha256(
        json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "id": str(draft.get("id") or f"override-{digest}"),
        "kind": kind,
        "name": str(draft.get("name") or "draft"),
        "description": str(draft.get("description") or ""),
        "parts": parts,
        "revision": 0,
        "created_at": None,
        # Part of the system prompt cache key, so a draft never reuses a cached live prompt.
        "updated_at": f"override-{digest}",
        "updated_by": None,
    }


def records_logs() -> bool:
    overrides = _CURRENT.get()
    return overrides is None or overrides.record_logs


def approves_all() -> bool:
    overrides = _CURRENT.get()
    return overrides is not None and overrides.approve_all


def durable_tools() -> bool:
    overrides = _CURRENT.get()
    return overrides is None or overrides.durable_tools

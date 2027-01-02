"""Frozen per-run project allowlist, applied before every capability assembly."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, replace
from threading import Lock
from typing import Optional

from core.agent.assembly.capability_selection import CapabilitySelection, merged
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.selection import capabilities
from core.capabilities.catalog import switches as catalog
from core.capabilities.plugins.progressive_loading.resolution import finalize_resolution
from core.foundation.auth.edition import resolve_project_permission
from core.foundation.db import engine as db_engine
from core.foundation.db.models import ChatSession, Project
from core.foundation.harness.hooks import Decision, DecisionKind, HookSpec, HookStage
from core.workspace.projects.constants import ENVIRONMENT_FIELDS
from core.workspace.projects.environment import resources as environment_resources
from core.workspace.projects.environment.dependencies import expand_environment
from core.workspace.projects.environment.service import ProjectEnvironmentService
from core.workspace.sandbox.permissions import revision
from fastapi import HTTPException

# Compare-and-store only; resource lookups never run under this lock.
_snapshot_lock = Lock()


def _snapshot(context, key, value):
    with _snapshot_lock:
        if context.get(key) is None:
            context[key] = value
        return context[key]


@dataclass(frozen=True)
class ProjectEnvironmentPolicy:
    agent_ids: frozenset[str]
    plugin_ids: frozenset[str]
    skill_ids: frozenset[str]
    mcp_ids: frozenset[str]
    custom: bool = True
    # Authorization stamp the policy was resolved at (None: never trusted as
    # current). Not part of the policy itself: equal policies may differ here.
    verified_at: Optional[tuple] = field(default=None, compare=False)

    def check_invocation(self, request):
        checks = (
            (self.skill_ids, [request.required_skill_id, *(request.invoked_skill_ids or [])]),
            (self.mcp_ids, [*(request.required_mcp_ids or []), *(request.invoked_mcp_ids or [])]),
            (self.plugin_ids, [request.required_plugin_id]),
            (self.agent_ids, [getattr(request.user_agent, "agent_id", None)]),
        )
        for allowed, requested in checks:
            if any(ident and ident not in allowed for ident in requested):
                raise HTTPException(403, "所选能力未绑定到此项目，或当前用户没有使用权限")

    def restrict(self, request, *, resolve_defaults=True):
        if resolve_defaults and request.enabled_skill_ids is None:
            request.enabled_skill_ids = capabilities.effective_main_available_skills()
        if resolve_defaults and request.enabled_mcp_ids is None:
            request.enabled_mcp_ids = list(catalog.get_enabled_ids("mcp"))
        if request.enabled_skill_ids is not None:
            request.enabled_skill_ids = [
                sid for sid in request.enabled_skill_ids if sid in self.skill_ids
            ]
        if request.enabled_mcp_ids is not None:
            request.enabled_mcp_ids = [
                sid for sid in request.enabled_mcp_ids if sid in self.mcp_ids
            ]
        request.visible_subagents = [
            item for item in (request.visible_subagents or []) if item["agent_id"] in self.agent_ids
        ]

    def restrict_sticky(self, sticky):
        sticky.keep(skill_ids=self.skill_ids, mcp_ids=self.mcp_ids, plugin_ids=self.plugin_ids)

    def restrict_plugins(self, resolution, request):
        if resolution is None:
            return None
        old_skills, old_mcps = resolution.deferred_skill_ids, resolution.deferred_mcp_ids
        for name in ("directory", "deferred"):
            entries = [p for p in getattr(resolution, name) if p.install_id in self.plugin_ids]
            for plugin in entries:
                plugin.skill_ids = [s for s in plugin.skill_ids if s in self.skill_ids]
                plugin.mcp_ids = [m for m in plugin.mcp_ids if m in self.mcp_ids]
                plugin.bound_mcp_ids = [m for m in plugin.bound_mcp_ids if m in self.mcp_ids]
            setattr(resolution, name, entries)
        finalize_resolution(resolution, resolution.directory)
        # A disallowed plugin sharing an allowed loose skill must not consume
        # that skill's registration through progressive deferral.
        request.enabled_skill_ids = merged(
            request.enabled_skill_ids or [], old_skills - resolution.deferred_skill_ids
        )
        request.enabled_mcp_ids = merged(
            request.enabled_mcp_ids or [], old_mcps - resolution.deferred_mcp_ids
        )
        self.restrict(request)
        return resolution if resolution.directory else None

    def narrow(self, request: AgentRequest, selection: CapabilitySelection) -> None:
        """Bring the request and everything selected so far back inside the project's allowance."""
        self.restrict_sticky(selection.sticky)
        selection.plugins = self.restrict_plugins(selection.plugins, request)
        self.restrict(request)
        selection.bound_skill_ids = [s for s in selection.bound_skill_ids if s in self.skill_ids]
        selection.skill_mcp_ids = [m for m in selection.skill_mcp_ids if m in self.mcp_ids]
        selection.servers.keys = [k for k in selection.servers.keys if k in self.mcp_ids]
        selection.mode = replace(
            selection.mode,
            plugin_ids=tuple(p for p in selection.mode.plugin_ids if p in self.plugin_ids),
        )


def _resolve(request):
    """The run's project environment policy (blocking).

    The chat row is read here, after the stamp, never from an earlier read of the
    turn: a chat moved to another project meanwhile must leave the stamp behind.
    """
    # Read before the facts: a grant written meanwhile leaves this stamp behind.
    stamp = revision.authorization_stamp()
    context = request.project_ctx if request.project_ctx is not None else {}
    project_id = context.get("project_id")
    with db_engine.SessionLocal() as db:
        # Covers workers whose callers only know the persistent chat id.
        chat = db.get(ChatSession, request.chat_id) if request.chat_id else None
        if request.chat_id and chat is None:
            # A chat created later does not move the stamp; keep re-checking.
            stamp = None
        if chat and chat.project_id:
            if project_id and project_id != chat.project_id:
                raise HTTPException(403, "对话与项目不匹配")
            project_id = chat.project_id
        if not project_id:
            return None
        project = db.get(Project, project_id)
        if not project or project.deleted_at or not request.current_user_id:
            raise HTTPException(403, "项目不可用")
        level = resolve_project_permission(db, request.current_user_id, project)
        if level == "none":
            raise HTTPException(403, "没有项目访问权限")
        context["project_id"] = project_id
        # This field is populated exclusively by server-side project context
        # builders. Keeping it in the parent context freezes settings for child
        # runs even when the project is edited while a response is executing.
        config = context.get("project_environment_config")
        if config is None:
            config = _snapshot(
                context, "project_environment_config", ProjectEnvironmentService(db).read(project)
            )
        # The live authorization: revoked grants narrow a frozen run. Callers
        # recompute it only when the stamp moved (validate_project_environment).
        graph = environment_resources.environment_resources(db, request.current_user_id)
        frozen = context.get("project_environment_effective")
        if frozen is None:
            # setdefault gives concurrent plan steps the first completed
            # snapshot, not independently expanded dependency graphs.
            frozen = _snapshot(
                context,
                "project_environment_effective",
                expand_environment(config, graph)["effective"],
            )
        # Revoked ownership/admin permissions may narrow a frozen run. They
        # can never widen it. A project-settings edit alone keeps this snapshot.
        effective = {
            name: frozenset(frozen[name]) & frozenset(graph[name]) for name in ENVIRONMENT_FIELDS
        }
    request.project_ctx = context
    return ProjectEnvironmentPolicy(
        **effective, custom=config["mode"] == "custom", verified_at=stamp
    )


async def bind_project_environment(request):
    """Freeze what the chat's project allows; None outside a project.

    Reads the chat and project rows and the user's current grants. Writes
    ``request.project_environment`` and ``project_ctx``; narrows the enabled lists.
    """
    policy = await asyncio.to_thread(_resolve, request)
    request.project_environment = policy
    if policy is not None:
        policy.check_invocation(request)
        if policy.custom and request.user_agent is None and not request.isolated:
            request.enabled_skill_ids = sorted(policy.skill_ids)
            request.enabled_mcp_ids = sorted(policy.mcp_ids)
        # Assembly resolves ambient defaults after sticky preparation.
        policy.restrict(request, resolve_defaults=False)
    return policy


def validate_project_environment(request):
    """Current authorization may narrow a run; project setting edits cannot widen it.

    Blocking (runs off the event loop). While no grant write moved the
    authorization stamp the policy is still current and nothing is recomputed.
    """
    policy = request.project_environment
    if policy is None:
        return
    if policy.verified_at is not None and revision.authorization_stamp() == policy.verified_at:
        return
    current = _resolve(request)
    if current != policy:
        removed = {
            name: sorted(getattr(policy, name) - getattr(current, name, frozenset()))
            for name in ENVIRONMENT_FIELDS
        }
        logging.getLogger(__name__).warning(
            "project_environment_revoked run_id=%s removed=%s project_available=%s",
            getattr(request, "run_id", None),
            removed,
            current is not None,
        )
        raise HTTPException(403, "项目资源权限已变更，本轮已暂停，请重新发起对话")
    # Same policy, verified at a newer stamp.
    request.project_environment = replace(policy, verified_at=current.verified_at)


def project_environment_hook(request):
    """Recheck project authorization before the framework starts tool I/O."""

    async def authorize(invocation):
        try:
            await asyncio.to_thread(validate_project_environment, request)
        except HTTPException as error:
            return Decision(
                DecisionKind.REJECT,
                reason=str(error.detail),
                patch={
                    "tool_response": {
                        "content": [{"type": "text", "text": str(error.detail)}],
                        "state": "denied",
                        "metadata": {"project_environment_denied": True},
                    }
                },
            )
        return Decision()

    return HookSpec(
        "project_environment_authorization",
        HookStage.BEFORE_TOOL,
        authorize,
        priority=50,
        timeout_ms=30000,
        mutable_fields=frozenset({"tool_response"}),
    )

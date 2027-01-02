"""Resource policy evaluation; callers supply one immutable dispatch runtime."""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from core.agent.interaction import confirmation
from core.foundation.config import local_mode
from core.foundation.db.threads import run_db
from core.foundation.harness.registry import host_runtime
from core.foundation.infra.hashing import stable_json_hash
from core.workspace.sandbox.constants import (
    DELETE,
    DESTRUCTIVE_OPS,
    DOMAIN_APPROVAL,
    DOMAIN_DENY,
    DOMAIN_LOCAL_COMMAND,
    DOMAIN_LOCAL_PATH,
    DOMAIN_MYSPACE,
    FAIL_CLOSED_MODE,
    FALLBACK_ALLOW,
    KIND_LOCAL_CMD,
    KIND_LOCAL_PATH_PREFIX,
    KIND_TOOL_PERMISSION,
    NETWORK,
    OP_LOCAL_EXEC,
    OP_LOCAL_READ,
    OP_LOCAL_WRITE,
    PRIVILEGE,
    READ,
    SYSTEM_WRITE,
    UNCONFINED_APPROVAL_MODES,
)
from core.workspace.sandbox.path_rules import paths
from core.workspace.sandbox.path_rules.resolution import to_physical_path, workspace_directory
from core.workspace.sandbox.permissions import evaluator, os_gate
from core.workspace.sandbox.permissions.approval import preset_answers
from core.workspace.sandbox.permissions.models import Grant, Policy, danger_categories
from core.workspace.sandbox.permissions.paths import intersects_system_write_area
from core.workspace.sandbox.permissions.revision import (
    DispatchFacts,
    RunAuthorization,
    authorization_stamp,
)
from core.workspace.sandbox.permissions.tickets import (
    LocalCommandAuthorization,
    PermissionIntent,
    PermissionOutcome,
    PermissionRuntime,
    PermissionTicket,
    call_args,
)
from core.workspace.sandbox.permissions.tool_specs import (
    ToolPermissionRegistry,
    one_shot_write_root,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IntentVerdict:
    """One intent's outcome; a ``payload`` is what the model reads instead of the tool running."""

    reasons: Sequence[str] = ()
    payload: Optional[dict[str, Any]] = None
    local_command: Optional[LocalCommandAuthorization] = None


def _blocked(error: str, **extra: Any) -> dict[str, Any]:
    return {"error": error, "blocked": True, **extra}


def _denied(tool: str, error: str, reason: str) -> PermissionOutcome:
    audit = {"decision": "deny", "tool": tool, "reason": reason}
    return PermissionOutcome(False, payload=_blocked(error), audit=audit)


def _platform() -> str:
    return "windows" if os.name == "nt" else "posix"


def _local_security(mode: str) -> tuple[str, Sequence[Any], Policy]:
    """``(preset, grants, policy)`` of this machine; unreadable configuration grants nothing."""
    try:
        grants, policy = host_runtime.security_for_gate(mode)
        return mode, grants, policy
    except Exception:  # unreadable configuration must never grant access
        logger.exception("[tool-permission] local security config unreadable; failing closed")
        danger = dict.fromkeys((DELETE, SYSTEM_WRITE, NETWORK, PRIVILEGE), "block")
        policy = Policy(out_of_scope="block", workspace_write="block", danger=danger)
        return FAIL_CLOSED_MODE, [], policy


class ToolPermissionService:
    """Policy decision point for explicitly governed native and MCP tools."""

    def __init__(
        self,
        registry: ToolPermissionRegistry,
        runtime: PermissionRuntime,
        *,
        authorization: Optional[RunAuthorization] = None,
    ) -> None:
        self.registry = registry
        self.runtime = runtime
        # The run's memo of stored authorization facts; without one every
        # dispatch reads them afresh.
        self.authorization = authorization or RunAuthorization()
        self._asked = False

    async def authorize(
        self, tool_call: Any, facts: Optional[DispatchFacts] = None
    ) -> PermissionOutcome:
        """Decide one call. ``facts`` were read for it off the event loop by the
        caller (account preset already applied to ``self.runtime``); without them
        the scope and intents are read here, off the loop when a project scope
        is involved."""
        self._asked = False
        name = str(getattr(tool_call, "name", "") or "")
        call_id = str(getattr(tool_call, "id", "") or "")
        args = call_args(tool_call)
        spec = self.registry.get(name)
        if spec is None:
            audit = {"decision": "allow_unregistered", "tool": name, "tool_call_id": call_id}
            return PermissionOutcome(True, audit=audit)
        if facts is None:
            facts = await self._read_facts(spec, args)
        if (stopped := self._stopped_by_facts(name, facts)) is not None:
            return stopped

        reasons: list[str] = ["trusted_unattended_run"] if self.runtime.default_allow else []
        local_command: Optional[LocalCommandAuthorization] = None
        for intent in facts.intents:
            verdict = await self._authorize_intent(intent)
            reasons.extend(verdict.reasons)
            local_command = verdict.local_command or local_command
            if (payload := verdict.payload) is not None:
                audit = {
                    "decision": "allow_deduplicated" if payload.get("ok") else "deny",
                    "tool": name,
                    "tool_call_id": call_id,
                    "intent": intent.audit_dict(),
                    "reasons": list(verdict.reasons),
                }
                return PermissionOutcome(False, payload=payload, audit=audit)

        scope = facts.scope
        if scope is not None and self._asked:
            # Access may have been revoked while the user was deciding.
            try:
                scope = await run_db(self._scope_verdict)
            except Exception:  # noqa: BLE001 - an unreadable scope never runs the tool
                logger.exception("[tool-permission] project scope unreadable tool=%s", name)
                return _denied(name, "暂时无法读取执行权限，请稍后重试", "policy_unavailable")
        return self._allowed(
            PermissionTicket(
                tool_name=name,
                tool_call_id=call_id,
                args_hash=stable_json_hash(args),
                spec_key=spec.key,
                intents=facts.intents,
                local_command=local_command,
                reasons=tuple(dict.fromkeys(reasons)),
                project_scope=scope,
            )
        )

    async def _read_facts(self, spec: Any, args: dict[str, Any]) -> DispatchFacts:
        prepare = self.authorization.prepare
        if self.runtime.project_scope is None:
            return prepare(self.runtime, spec, args, account=False)
        return await run_db(prepare, self.runtime, spec, args, account=False)

    def _stopped_by_facts(self, tool: str, facts: DispatchFacts) -> Optional[PermissionOutcome]:
        """The refusal when what the call is decided on is unreadable or out of date."""
        try:
            if isinstance(facts.scope, BaseException):
                raise facts.scope
            # A stale local folder stops the call before anything is asked.
            if facts.scope is not None and self.runtime.project_scope.is_local:
                if stale := facts.scope.read_error:
                    return PermissionOutcome(False, payload=_blocked(stale["error"]))
            if isinstance(facts.intents, BaseException):
                raise facts.intents
        except Exception as exc:  # noqa: BLE001 - declaration failures fail closed
            logger.exception("[tool-permission] resolver failed tool=%s", tool)
            return _denied(tool, f"权限声明解析失败，工具已拒绝执行：{exc}", "resolver_failed")
        return None

    def _allowed(self, ticket: PermissionTicket) -> PermissionOutcome:
        audit = ticket.audit_dict()
        if self.runtime.default_allow:
            audit["decision"] = "allow_trusted_unattended"
        logger.info(
            "[tool-permission] decision=%s tool=%s call=%s intents=%s reasons=%s",
            audit["decision"],
            ticket.tool_name,
            ticket.tool_call_id,
            [intent.domain for intent in ticket.intents],
            ticket.reasons,
        )
        return PermissionOutcome(True, ticket=ticket, audit=audit)

    def _scope_verdict(self):
        """This dispatch's project scope verdict (blocking; run off the event loop).

        Stored project access is reused from the run's memo until a grant write
        moves its revision; a local folder is still checked on every dispatch.
        """
        scope, actor = self.runtime.project_scope, self.runtime.user_id
        return self.authorization.scope_verdict(authorization_stamp(), scope, actor)

    async def _authorize_intent(self, intent: PermissionIntent) -> IntentVerdict:
        if intent.domain == DOMAIN_DENY:
            return IntentVerdict((intent.summary,), _blocked(intent.summary))
        if intent.domain == DOMAIN_LOCAL_PATH:
            return await self._authorize_local_path(intent)
        if intent.domain == DOMAIN_LOCAL_COMMAND:
            return await self._authorize_local_command(intent)
        if intent.domain == DOMAIN_MYSPACE:
            return await self._authorize_approval(intent, interactive=self.runtime.interactive)
        if intent.domain == DOMAIN_APPROVAL:
            interactive = self.runtime.approval_available
            return await self._authorize_approval(intent, interactive=interactive)
        error = f"未知权限域 {intent.domain!r}，工具已拒绝执行"
        return IntentVerdict(("unknown_permission_domain",), _blocked(error))

    # ── Asking ───────────────────────────────────────────────────────

    async def _confirm(
        self, *, op: str, target: str, interactive: bool, summary: str, kind: str
    ) -> Optional[dict[str, Any]]:
        """Ask the user; None when they agreed, else what the model reads instead."""
        interactive = bool(interactive and self.runtime.chat_id)
        self._asked = self._asked or interactive
        return await confirmation.gate(
            chat_id=self.runtime.chat_id,
            approval_user_id=self.runtime.account_approver,
            op=op,
            logical_path=target,
            interactive=interactive,
            summary=summary,
            kind=kind,
        )

    def _answers_for_user(self, *, dangerous: bool) -> bool:
        return self.runtime.default_allow or preset_answers(
            self.runtime.approval_mode, dangerous=dangerous
        )

    def _no_ui_pass_through(self, intent: PermissionIntent) -> bool:
        can_ask = self.runtime.approval_available and self.runtime.chat_id
        return not can_ask and intent.on_no_ui == FALLBACK_ALLOW

    async def _authorize_approval(
        self, intent: PermissionIntent, *, interactive: bool
    ) -> IntentVerdict:
        op = intent.op or intent.action
        mode = self.runtime.approval_mode
        if self._answers_for_user(dangerous=op in DESTRUCTIVE_OPS):
            logger.info(
                "[tool-permission] preset=%s answered the confirmation; not asking op=%s target=%r",
                mode,
                op,
                intent.target,
            )
            return IntentVerdict((f"approved_by_preset:{mode}",))
        if not interactive and intent.on_no_ui == FALLBACK_ALLOW:
            logger.info(
                "[tool-permission] no approval UI; declared pass-through op=%s target=%r",
                op,
                intent.target,
            )
            return IntentVerdict((f"no_approval_ui_pass_through:{op}",))
        blocked = await self._confirm(
            op=op,
            target=intent.target,
            interactive=interactive,
            summary=intent.summary,
            kind=intent.kind or KIND_TOOL_PERMISSION,
        )
        return IntentVerdict(payload=blocked)

    # ── This machine (desktop local mode) ────────────────────────────

    @property
    def _session(self) -> Optional[str]:
        return self.runtime.sandbox_session_id or self.runtime.chat_id

    def _execution_directory(self) -> str:
        return workspace_directory(self._session, scope=self.runtime.project_scope)

    def _session_workspace(self) -> str:
        if not self._session:
            return paths.WORKSPACE
        return paths.session_root(paths.WORKSPACE, str(self._session))

    async def _authorize_local_path(self, intent: PermissionIntent) -> IntentVerdict:
        if not local_mode.local_mode_enabled():
            return IntentVerdict()
        mode = self.runtime.approval_mode
        _, grants, policy = await asyncio.to_thread(_local_security, mode)
        verdict = evaluator.evaluate_local_path(
            intent.target,
            intent=intent.action,
            grants=grants,
            policy=policy,
            workspace_root=self._session_workspace(),
            platform=_platform(),
        )
        reasons = verdict.reasons
        logger.info(
            "[tool-permission] local-path decision=%s action=%s path=%r reasons=%s",
            verdict.decision,
            intent.action,
            intent.target,
            reasons,
        )
        if verdict.decision == "deny":
            error = (
                f"该本机文件操作被安全策略拦截（{'、'.join(reasons)}）。"
                "如确需访问，请在「设置 → 本地权限」调整授权后重试。"
            )
            return IntentVerdict(reasons, _blocked(error))
        if verdict.decision != "confirm":
            return IntentVerdict(reasons)
        if self._answers_for_user(dangerous=bool(danger_categories(reasons))):
            return IntentVerdict([*reasons, f"approved_by_preset:{mode}"])
        if self._no_ui_pass_through(intent):
            return IntentVerdict([*reasons, "no_approval_ui_pass_through:local_path"])
        blocked = await self._confirm(
            op=OP_LOCAL_READ if intent.action == READ else OP_LOCAL_WRITE,
            target=intent.target,
            interactive=self.runtime.approval_available,
            summary=intent.summary,
            kind=f"{KIND_LOCAL_PATH_PREFIX}{intent.action}",
        )
        return IntentVerdict(reasons, blocked or None)

    async def _authorize_local_command(self, intent: PermissionIntent) -> IntentVerdict:
        if not local_mode.local_mode_enabled():
            return IntentVerdict()
        mode, grants, policy = await asyncio.to_thread(_local_security, self.runtime.approval_mode)
        workspace = paths.WORKSPACE
        own_root = [Grant(workspace, "readwrite")] if workspace != "/workspace" else []
        verdict = evaluator.evaluate_local_command(
            intent.target,
            cwd=self._execution_directory(),
            grants=[*grants, *own_root],
            policy=policy,
            workspace_root=self._session_workspace(),
            platform=_platform(),
        )
        reasons = verdict.reasons
        if verdict.decision == "deny":
            error = (
                f"该命令被本地安全策略拦截（{'、'.join(reasons)}）。"
                "如确需执行，请在「设置 → 本地权限」调整策略后重试。"
            )
            return IntentVerdict(reasons, _blocked(error, exit_code=-1))
        if (
            verdict.decision == "confirm"
            and not self._answers_for_user(dangerous=bool(danger_categories(reasons)))
            and not self._no_ui_pass_through(intent)
        ):
            blocked = await self._confirm(
                op=OP_LOCAL_EXEC,
                target=intent.target[:160],
                interactive=self.runtime.approval_available,
                summary=intent.summary + (f"（{'、'.join(reasons)}）" if reasons else ""),
                kind=KIND_LOCAL_CMD,
            )
            if blocked is not None:
                return IntentVerdict(reasons, blocked)

        skill_roots = await asyncio.to_thread(os_gate.capability_skill_roots)
        access = self._local_access(mode, grants, policy, verdict.write_paths, skill_roots)
        command = LocalCommandAuthorization(
            command=intent.target,
            approval_mode=mode,
            workspace_root=self._session_workspace(),
            cwd=self._execution_directory(),
            access=access,
        )
        return IntentVerdict(reasons, local_command=command)

    def _physical(self, logical: str) -> str:
        try:
            return to_physical_path(
                logical,
                self.runtime.user_id,
                session_id=self._session,
                scope=self.runtime.project_scope,
            )
        except Exception:  # noqa: BLE001
            return logical

    def _local_access(
        self,
        mode: str,
        grants: Sequence[Any],
        policy: Policy,
        write_targets: Sequence[str],
        skill_roots: Sequence[str],
    ) -> os_gate.LocalAccessDecision:
        """What the operating system lets an approved command read and write."""
        may_write = policy.workspace_write != "block"
        system_write_allowed = policy.disposition_for(SYSTEM_WRITE) == "allow"
        writable: list[str] = [paths.WORKSPACE] if may_write else []

        def admit(candidate: Optional[str]) -> None:
            if not candidate or candidate in writable:
                return
            if not system_write_allowed and intersects_system_write_area(candidate, _platform()):
                logger.info("[tool-permission] refusing system-area writable root %r", candidate)
                return
            writable.append(candidate)

        readable: list[str] = []
        for grant in grants:
            if grant.mode == "readwrite" and may_write:
                admit(grant.path)
            else:
                readable.append(grant.path)
        if may_write:
            for target in write_targets:
                admit(one_shot_write_root(self._physical(target)))
        readable.extend(skill_roots)
        return os_gate.LocalAccessDecision(
            approval_mode=mode,
            unconfined=mode in UNCONFINED_APPROVAL_MODES,
            writable_roots=tuple(writable),
            readable_roots=tuple(dict.fromkeys(readable)),
            denied_paths=os_gate.protected_read_paths(),
            writable_scratch=may_write,
            network_allowed=policy.disposition_for(NETWORK) != "block",
        )

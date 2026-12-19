"""Resource policy evaluation; callers supply one immutable dispatch runtime."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Optional, Sequence

from core.db.threads import run_db
from core.sandbox.constants import (
    DESTRUCTIVE_OPS, DOMAIN_APPROVAL, DOMAIN_DENY, DOMAIN_LOCAL_COMMAND, DOMAIN_LOCAL_PATH, DOMAIN_MYSPACE,
    FAIL_CLOSED_MODE, FALLBACK_ALLOW, KIND_LOCAL_CMD, KIND_LOCAL_PATH_PREFIX, KIND_TOOL_PERMISSION,
    OP_LOCAL_EXEC, OP_LOCAL_READ, OP_LOCAL_WRITE, READ, UNCONFINED_APPROVAL_MODES,
)
from core.sandbox.permissions.approval import _preset_answers
from core.sandbox.permissions.dispatch_models import (
    LocalCommandAuthorization, PermissionIntent, PermissionOutcome, PermissionRuntime, PermissionTicket,
    _call_args, _json_hash,
)
from core.sandbox.permissions.tool_specs import ToolPermissionRegistry, _one_shot_write_root
from core.sandbox.permissions.revision import DispatchFacts, RunAuthorization

logger = logging.getLogger(__name__)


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

    @staticmethod
    def _blocked(error: str, **extra: Any) -> dict[str, Any]:
        return {"error": error, "blocked": True, **extra}

    async def _gate_confirm(
        self, *, op: str, logical_path: str, interactive: bool, summary: str, kind: str,
    ) -> Optional[dict[str, Any]]:
        from core.llm.tools import confirmation as confirm

        self._asked = self._asked or bool(interactive and self.runtime.chat_id)
        return await confirm.gate(
            chat_id=self.runtime.chat_id,
            approval_user_id=self.runtime.account_approver,
            op=op,
            logical_path=logical_path,
            interactive=bool(interactive and self.runtime.chat_id),
            summary=summary,
            kind=kind,
        )

    async def authorize(self, tool_call: Any, facts: Optional[DispatchFacts] = None) -> PermissionOutcome:
        """Decide one call. ``facts`` were read for it off the event loop by the
        caller (account preset already applied to ``self.runtime``); without them
        the scope and intents are read here, off the loop when a project scope
        is involved."""
        self._asked = False
        name = str(getattr(tool_call, "name", "") or "")
        call_id = str(getattr(tool_call, "id", "") or "")
        args = _call_args(tool_call)
        spec = self.registry.get(name)
        if spec is None:
            return PermissionOutcome(
                True,
                audit={
                    "decision": "allow_unregistered",
                    "tool": name,
                    "tool_call_id": call_id,
                },
            )
        if facts is None:
            prepare = self.authorization.prepare
            facts = (
                await run_db(prepare, self.runtime, spec, args, account=False)
                if self.runtime.project_scope is not None
                else prepare(self.runtime, spec, args, account=False)
            )
        try:
            verdict, intents = facts.scope, facts.intents
            if isinstance(verdict, BaseException):
                raise verdict
            # A stale local folder stops the call before anything is asked.
            if verdict is not None and self.runtime.project_scope.is_local and verdict.read_error:
                return PermissionOutcome(
                    False, payload=self._blocked(verdict.read_error["error"])
                )
            if isinstance(intents, BaseException):
                raise intents
        except Exception as exc:  # noqa: BLE001 - declaration failures fail closed
            logger.exception("[tool-permission] resolver failed tool=%s", name)
            return PermissionOutcome(
                False,
                payload=self._blocked(f"权限声明解析失败，工具已拒绝执行：{exc}"),
                audit={"decision": "deny", "tool": name, "reason": "resolver_failed"},
            )

        reasons: list[str] = ["trusted_unattended_run"] if self.runtime.default_allow else []
        local_command: Optional[LocalCommandAuthorization] = None
        for intent in intents:
            result = await self._authorize_intent(intent)
            reasons.extend(result.get("reasons") or [])
            if result.get("local_command") is not None:
                local_command = result["local_command"]
            if (intent_payload := result.get("payload")) is not None:
                return PermissionOutcome(
                    False,
                    payload=intent_payload,
                    audit={
                        "decision": "allow_deduplicated" if intent_payload.get("ok") else "deny",
                        "tool": name,
                        "tool_call_id": call_id,
                        "intent": intent.audit_dict(),
                        "reasons": list(result.get("reasons") or []),
                    },
                )

        if verdict is not None and self._asked:
            # Access may have been revoked while the user was deciding.
            try:
                verdict = await run_db(self._scope_verdict)
            except Exception:  # noqa: BLE001 - an unreadable scope never runs the tool
                logger.exception("[tool-permission] project scope unreadable tool=%s", name)
                return PermissionOutcome(
                    False,
                    payload=self._blocked("暂时无法读取执行权限，请稍后重试"),
                    audit={"decision": "deny", "tool": name, "reason": "policy_unavailable"},
                )
        ticket = PermissionTicket(
            tool_name=name, tool_call_id=call_id, args_hash=_json_hash(args),
            spec_key=spec.key, intents=intents, local_command=local_command,
            reasons=tuple(dict.fromkeys(reasons)),
            project_scope=verdict,
        )
        audit = ticket.audit_dict()
        if self.runtime.default_allow:
            audit["decision"] = "allow_trusted_unattended"
        logger.info(
            "[tool-permission] decision=%s tool=%s call=%s intents=%s reasons=%s",
            audit["decision"], name, call_id, [i.domain for i in intents], ticket.reasons,
        )
        return PermissionOutcome(True, ticket=ticket, audit=audit)

    def _scope_verdict(self):
        """This dispatch's project scope verdict (blocking; run off the event loop).

        Stored project access is reused from the run's memo until a grant write
        moves its revision; a local folder is still checked on every dispatch.
        """
        from core.sandbox.permissions.revision import authorization_stamp

        scope, actor = self.runtime.project_scope, self.runtime.user_id
        return self.authorization.scope_verdict(authorization_stamp(), scope, actor)

    def _answers_for_user(self, *, dangerous: bool) -> bool:
        return self.runtime.default_allow or _preset_answers(self.runtime.approval_mode, dangerous=dangerous)

    def _no_ui_pass_through(self, intent: PermissionIntent) -> bool:
        return not (self.runtime.approval_available and self.runtime.chat_id) and intent.on_no_ui == FALLBACK_ALLOW

    async def _authorize_intent(self, intent: PermissionIntent) -> dict[str, Any]:
        if intent.domain == DOMAIN_DENY:
            return {"payload": self._blocked(intent.summary), "reasons": [intent.summary]}
        if intent.domain == DOMAIN_LOCAL_PATH:
            return await self._authorize_local_path(intent)
        if intent.domain == DOMAIN_LOCAL_COMMAND:
            return await self._authorize_local_command(intent)
        if intent.domain == DOMAIN_MYSPACE:
            return await self._authorize_approval(intent, interactive=self.runtime.interactive)
        if intent.domain == DOMAIN_APPROVAL:
            return await self._authorize_approval(intent, interactive=self.runtime.approval_available)
        return {"payload": self._blocked(f"未知权限域 {intent.domain!r}，工具已拒绝执行"), "reasons": ["unknown_permission_domain"]}

    def _safe_local_security(self):
        from core.sandbox.constants import DELETE, NETWORK, PRIVILEGE, SYSTEM_WRITE
        from core.sandbox.permissions.models import Policy

        mode = self.runtime.approval_mode
        try:
            from core.harness.registry.local_files import security_for_gate

            grants, policy = security_for_gate(mode)
            return mode, grants, policy
        except Exception:  # unreadable configuration must never grant access
            logger.exception("[tool-permission] local security config unreadable; failing closed")
            return (
                FAIL_CLOSED_MODE,
                [],
                Policy(
                    out_of_scope="block", workspace_write="block",
                    danger={DELETE: "block", SYSTEM_WRITE: "block", NETWORK: "block", PRIVILEGE: "block"},
                ),
            )

    def _execution_directory(self) -> str:
        from core.sandbox.workspace.resolution import workspace_directory

        return workspace_directory(self.runtime.sandbox_session_id or self.runtime.chat_id, scope=self.runtime.project_scope)

    def _session_workspace(self) -> str:
        from core.sandbox.workspace.paths import WORKSPACE, session_root

        session = self.runtime.sandbox_session_id or self.runtime.chat_id
        return session_root(WORKSPACE, str(session)) if session else WORKSPACE

    async def _authorize_local_path(self, intent: PermissionIntent) -> dict[str, Any]:
        from core.config.local_mode import local_mode_enabled

        if not local_mode_enabled():
            return {}
        from core.sandbox.permissions.evaluator import evaluate_local_path
        from core.sandbox.permissions.models import danger_categories

        _mode, grants, policy = await asyncio.to_thread(self._safe_local_security)
        verdict = evaluate_local_path(
            intent.target, intent=intent.action, grants=grants, policy=policy,
            workspace_root=self._session_workspace(), platform="windows" if os.name == "nt" else "posix",
        )
        logger.info("[tool-permission] local-path decision=%s action=%s path=%r reasons=%s", verdict.decision, intent.action, intent.target, verdict.reasons)
        if verdict.decision == "deny":
            return {
                "payload": self._blocked("该本机文件操作被安全策略拦截（" + "、".join(verdict.reasons) + "）。如确需访问，请在「设置 → 本地权限」调整授权后重试。"),
                "reasons": verdict.reasons,
            }
        if verdict.decision != "confirm":
            return {"reasons": verdict.reasons}
        if self._answers_for_user(dangerous=bool(danger_categories(verdict.reasons))):
            return {"reasons": [*verdict.reasons, f"approved_by_preset:{self.runtime.approval_mode}"]}
        if self._no_ui_pass_through(intent):
            return {"reasons": [*verdict.reasons, "no_approval_ui_pass_through:local_path"]}

        blocked = await self._gate_confirm(
            op=OP_LOCAL_READ if intent.action == READ else OP_LOCAL_WRITE,
            logical_path=intent.target,
            interactive=self.runtime.approval_available,
            summary=intent.summary,
            kind=f"{KIND_LOCAL_PATH_PREFIX}{intent.action}",
        )
        return {"payload": blocked, "reasons": verdict.reasons} if blocked else {"reasons": verdict.reasons}

    async def _authorize_local_command(self, intent: PermissionIntent) -> dict[str, Any]:
        from core.config.local_mode import local_mode_enabled

        if not local_mode_enabled():
            return {}
        from core.sandbox.permissions.evaluator import evaluate_local_command
        from core.sandbox.permissions.models import Grant, danger_categories
        from core.sandbox.permissions.os_gate import capability_skill_roots
        from core.sandbox.workspace.paths import WORKSPACE

        platform = "windows" if os.name == "nt" else "posix"
        approval_mode, grants, policy = await asyncio.to_thread(self._safe_local_security)
        eval_grants = list(grants)
        if WORKSPACE != "/workspace":
            eval_grants.append(Grant(WORKSPACE, "readwrite"))
        verdict = evaluate_local_command(
            intent.target, cwd=self._execution_directory(), grants=eval_grants,
            policy=policy, workspace_root=self._session_workspace(), platform=platform,
        )
        if verdict.decision == "deny":
            return {
                "payload": self._blocked(
                    "该命令被本地安全策略拦截（" + "、".join(verdict.reasons) + "）。如确需执行，请在「设置 → 本地权限」调整策略后重试。",
                    exit_code=-1,
                ),
                "reasons": verdict.reasons,
            }
        if (
            verdict.decision == "confirm"
            and not self._answers_for_user(dangerous=bool(danger_categories(verdict.reasons)))
            and not self._no_ui_pass_through(intent)
        ):
            blocked = await self._gate_confirm(
                op=OP_LOCAL_EXEC,
                logical_path=intent.target[:160],
                interactive=self.runtime.approval_available,
                summary=intent.summary + (f"（{'、'.join(verdict.reasons)}）" if verdict.reasons else ""),
                kind=KIND_LOCAL_CMD,
            )
            if blocked is not None:
                return {"payload": blocked, "reasons": verdict.reasons}

        skill_roots = await asyncio.to_thread(capability_skill_roots)
        return {
            "reasons": verdict.reasons,
            "local_command": self._local_command_authorization(
                command=intent.target, approval_mode=approval_mode, grants=grants, policy=policy,
                one_shot_write_targets=tuple(verdict.write_paths), skill_roots=skill_roots,
            ),
        }

    def _physical(self, logical: str) -> str:
        try:
            from core.sandbox.workspace.resolution import to_physical_path

            session = self.runtime.sandbox_session_id or self.runtime.chat_id
            return to_physical_path(logical, self.runtime.user_id, session_id=session, scope=self.runtime.project_scope)
        except Exception:  # noqa: BLE001
            return logical

    def _local_command_authorization(
        self, *, command: str, approval_mode: str, grants: Sequence[Any], policy: Any,
        one_shot_write_targets: Sequence[str] = (), skill_roots: Sequence[str] = (),
    ) -> LocalCommandAuthorization:
        from core.sandbox.constants import NETWORK, SYSTEM_WRITE
        from core.sandbox.permissions.os_gate import LocalAccessDecision, protected_read_paths
        from core.sandbox.permissions.paths import intersects_system_write_area
        from core.sandbox.workspace.paths import WORKSPACE

        platform = "windows" if os.name == "nt" else "posix"
        may_write = policy.workspace_write != "block"
        system_write_allowed = policy.disposition_for(SYSTEM_WRITE) == "allow"
        writable: list[str] = [WORKSPACE] if may_write else []

        def _admit(candidate: str) -> None:
            if not candidate or candidate in writable:
                return
            if not system_write_allowed and intersects_system_write_area(candidate, platform):
                logger.info("[tool-permission] refusing system-area writable root %r", candidate)
                return
            writable.append(candidate)

        readable: list[str] = []
        for grant in grants:
            if grant.mode == "readwrite" and may_write:
                _admit(grant.path)
            else:
                readable.append(grant.path)
        if may_write:
            for target in one_shot_write_targets:
                if root := _one_shot_write_root(self._physical(target)):
                    _admit(root)
        readable.extend(skill_roots)

        return LocalCommandAuthorization(
            command=command,
            approval_mode=approval_mode,
            workspace_root=self._session_workspace(),
            cwd=self._execution_directory(),
            access=LocalAccessDecision(
                approval_mode=approval_mode,
                unconfined=approval_mode in UNCONFINED_APPROVAL_MODES,
                writable_roots=tuple(writable),
                readable_roots=tuple(dict.fromkeys(readable)),
                denied_paths=protected_read_paths(),
                writable_scratch=may_write,
                network_allowed=policy.disposition_for(NETWORK) != "block",
            ),
        )

    async def _authorize_approval(self, intent: PermissionIntent, *, interactive: bool) -> dict[str, Any]:
        op = intent.op or intent.action
        if self._answers_for_user(dangerous=op in DESTRUCTIVE_OPS):
            logger.info("[tool-permission] preset=%s answered the confirmation; not asking op=%s target=%r", self.runtime.approval_mode, op, intent.target)
            return {"reasons": [f"approved_by_preset:{self.runtime.approval_mode}"]}
        if not interactive and intent.on_no_ui == FALLBACK_ALLOW:
            logger.info("[tool-permission] no approval UI; declared pass-through op=%s target=%r", op, intent.target)
            return {"reasons": [f"no_approval_ui_pass_through:{op}"]}

        blocked = await self._gate_confirm(
            op=op, logical_path=intent.target, interactive=interactive,
            summary=intent.summary, kind=intent.kind or KIND_TOOL_PERMISSION,
        )
        return {"payload": blocked} if blocked is not None else {}

"""Permission declarations, execution tickets and final effect guards."""

from __future__ import annotations

import json
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional, Sequence

from core.foundation.config import local_mode
from core.foundation.infra.hashing import stable_json_hash
from core.workspace.sandbox.constants import (
    APPROVAL_ASK,
    DOMAIN_LOCAL_PATH,
    FALLBACK_DENY,
    READ,
    WRITE,
)
from core.workspace.sandbox.oslayer import SandboxUnavailableError, SandboxUnenforceableError
from core.workspace.sandbox.oslayer.paths import is_within
from core.workspace.sandbox.permissions import os_gate
from core.workspace.sandbox.permissions.authority import ApprovalAuthority
from core.workspace.sandbox.permissions.paths import real_path

if TYPE_CHECKING:
    from core.workspace.projects.edition import ProjectScope
    from core.workspace.projects.source import ProjectScopeVerdict
    from core.workspace.sandbox.oslayer import SandboxLaunch


def call_args(tool_call: Any) -> dict[str, Any]:
    """The call's arguments as a mapping, whatever the model sent."""
    raw = getattr(tool_call, "input", "") or "{}"
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        parsed = {"_raw": str(raw)}
    return parsed if isinstance(parsed, dict) else {"_value": parsed}


@dataclass(frozen=True)
class PermissionRuntime:
    chat_id: Optional[str]
    user_id: Optional[str]
    interactive: bool
    approval_available: bool
    default_allow: bool = False
    approval_mode: str = APPROVAL_ASK
    authority: ApprovalAuthority = ApprovalAuthority.RUN
    read_only: bool = False
    sandbox_session_id: Optional[str] = None
    project_scope: Optional[ProjectScope] = None

    @property
    def account_approver(self) -> Optional[str]:
        return self.user_id if self.authority is ApprovalAuthority.ACCOUNT else None


@dataclass(frozen=True)
class PermissionIntent:
    domain: str
    action: str
    target: str
    summary: str
    op: str = ""
    kind: str = ""
    on_no_ui: str = FALLBACK_DENY

    def audit_dict(self) -> dict[str, str]:
        return {
            "domain": self.domain,
            "action": self.action,
            "target": self.target,
            "op": self.op,
            "kind": self.kind,
            "on_no_ui": self.on_no_ui,
        }


IntentResolver = Callable[[Mapping[str, Any], PermissionRuntime], Sequence[PermissionIntent]]


@dataclass(frozen=True)
class ToolPermissionSpec:
    key: str
    resolver: IntentResolver


class LocalConfinementUnavailableError(Exception):
    """The chosen preset requires OS confinement that this host cannot provide."""


@dataclass(frozen=True)
class LocalCommandAuthorization:
    command: str
    approval_mode: str
    access: os_gate.LocalAccessDecision
    workspace_root: str
    cwd: Optional[str] = None

    @property
    def confined(self) -> bool:
        return not self.access.unconfined

    def confine(self) -> Optional["SandboxLaunch"]:
        if not self.confined:
            return None
        access = self.access
        if not any(is_within(self.workspace_root, root) for root in access.writable_roots):
            access = replace(access, readable_roots=(*access.readable_roots, self.workspace_root))
        try:
            return os_gate.confine(os_gate.build_policy(access), os_gate.build_context())
        except (SandboxUnavailableError, SandboxUnenforceableError) as exc:
            raise LocalConfinementUnavailableError(
                f"{exc}；当前「{self.approval_mode}」权限档要求由操作系统强制隔离，"
                "已拒绝执行。可在输入框上方切换权限档，或在「设置 → 本地权限」调整授权范围后重试。"
            ) from exc


class TicketLifetime:
    """Shared mutability flag invalidated on dispatch exit even across spawned child tasks."""

    __slots__ = ("active",)

    def __init__(self) -> None:
        self.active = True

    def expire(self) -> None:
        self.active = False


@dataclass(frozen=True)
class PermissionTicket:
    tool_name: str
    tool_call_id: str
    args_hash: str
    spec_key: str
    intents: tuple[PermissionIntent, ...]
    local_command: Optional[LocalCommandAuthorization] = None
    reasons: tuple[str, ...] = ()
    lifetime: TicketLifetime = field(default_factory=TicketLifetime)
    # The run's project scope as checked for this dispatch; the file tools read
    # it instead of querying the database on the event loop.
    project_scope: Optional["ProjectScopeVerdict"] = None

    @property
    def active(self) -> bool:
        return self.lifetime.active

    def matches(self, tool_call: Any) -> bool:
        return (
            self.tool_name == str(getattr(tool_call, "name", "") or "")
            and self.tool_call_id == str(getattr(tool_call, "id", "") or "")
            and self.args_hash == stable_json_hash(call_args(tool_call))
        )

    def authorizes_path(self, path: str, action: str) -> bool:
        wanted = real_path(path)
        return any(
            intent.domain == DOMAIN_LOCAL_PATH
            and real_path(intent.target) == wanted
            and (intent.action == action or (intent.action == WRITE and action == READ))
            for intent in self.intents
        )

    def audit_dict(self) -> dict[str, Any]:
        return {
            "decision": "allow",
            "tool": self.tool_name,
            "tool_call_id": self.tool_call_id,
            "spec_key": self.spec_key,
            "intents": [i.audit_dict() for i in self.intents],
            "reasons": list(self.reasons),
            "local_command": (
                {
                    "approval_mode": self.local_command.approval_mode,
                    "confined": self.local_command.confined,
                    "write_paths": list(self.local_command.access.writable_roots),
                    "network_allowed": self.local_command.access.network_allowed,
                }
                if self.local_command is not None
                else None
            ),
        }


@dataclass(frozen=True)
class PermissionOutcome:
    proceed: bool
    ticket: Optional[PermissionTicket] = None
    payload: Mapping[str, Any] = field(default_factory=dict)
    audit: Mapping[str, Any] = field(default_factory=dict)


CURRENT_PERMISSION_TICKET: ContextVar[Optional[PermissionTicket]] = ContextVar(
    "jx_current_permission_ticket",
    default=None,
)


class PermissionEnforcementError(Exception):
    """Raised when execution lacks a matching pre-dispatch ticket (deliberately not OSError)."""


def require_local_path_permission(path: str, action: str) -> None:
    if not local_mode.local_mode_enabled():
        return
    ticket = CURRENT_PERMISSION_TICKET.get()
    if ticket is None or not ticket.active or not ticket.authorizes_path(path, action):
        raise PermissionEnforcementError(
            f"本机文件{action}缺少匹配的预执行授权票据，已拒绝访问：{path}"
        )


def current_local_command_authorization(command: str) -> Optional[LocalCommandAuthorization]:
    ticket = CURRENT_PERMISSION_TICKET.get()
    if ticket is None or not ticket.active:
        return None
    auth = ticket.local_command
    return auth if auth is not None and auth.command == command else None


def authorized_local_command(command: str) -> Optional[LocalCommandAuthorization]:
    if not local_mode.local_mode_enabled():
        return None
    authorization = current_local_command_authorization(command)
    if authorization is None:
        raise PermissionEnforcementError("本机命令缺少匹配的预执行授权票据，已拒绝执行")
    return authorization

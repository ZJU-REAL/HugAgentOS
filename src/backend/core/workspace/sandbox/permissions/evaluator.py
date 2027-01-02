"""Local-mode execution policy gate (defense-in-depth command/path classifier)."""

from __future__ import annotations

import functools
from typing import Callable, List, Optional

from core.workspace.sandbox.constants import (
    ALLOW, CONFIRM, DANGER_REASON_PREFIX, DENY, OUT_OF_SCOPE_WRITE, READ, SYSTEM_WRITE, WRITE,
)
from core.workspace.sandbox.permissions.models import EvalResult, Grant, Policy
from core.workspace.sandbox.permissions.paths import canonical, is_system_write_path, is_under
from core.workspace.sandbox.permissions.shell import (
    dangerous_categories, has_write_intent, mentioned_paths, write_targets,
)

_SEVERITY = {ALLOW: 0, CONFIRM: 1, DENY: 2}
_DISPOSITION_TO_DECISION = {"block": DENY, "confirm": CONFIRM, "allow": ALLOW}


def evaluate_local_path(
    path: str,
    *,
    intent: str,
    grants: Optional[List[Grant]] = None,
    policy: Optional[Policy] = None,
    workspace_root: str = "/workspace",
    platform: str = "posix",
    identity: Callable[[str, str], str] = canonical,
) -> EvalResult:
    """Judge one path. ``identity`` resolves paths; a command passes one that remembers them."""
    if intent not in (READ, WRITE):
        raise ValueError(f"unsupported local path intent: {intent}")
    grants, policy = grants or [], policy or Policy()
    resolved, workspace = identity(path, platform), identity(workspace_root, platform)
    decisions, reasons = [ALLOW], []

    if intent == WRITE:
        write_decision = _DISPOSITION_TO_DECISION[policy.workspace_write]
        decisions.append(write_decision)
        if write_decision != ALLOW:
            reasons.append(f"write intent: {resolved}")
        if is_system_write_path(resolved, platform):
            system_decision = _DISPOSITION_TO_DECISION[policy.disposition_for(SYSTEM_WRITE)]
            decisions.append(system_decision)
            if system_decision != ALLOW:
                reasons.append(f"{DANGER_REASON_PREFIX}{SYSTEM_WRITE}")

    if is_under(resolved, workspace, platform):
        scope_decision = ALLOW
    else:
        matching = [g for g in grants if is_under(resolved, identity(g.path, platform), platform)]
        if matching and (intent == READ or any(g.mode == "readwrite" for g in matching)):
            scope_decision = ALLOW
        else:
            scope_decision = _DISPOSITION_TO_DECISION[policy.out_of_scope]
            if scope_decision != ALLOW:
                reasons.append(f"{'read-only grant write' if matching else 'out-of-scope path'}: {resolved}")
                if intent == WRITE:
                    reasons.append(f"{DANGER_REASON_PREFIX}{OUT_OF_SCOPE_WRITE}")
    decisions.append(scope_decision)
    return EvalResult(decision=max(decisions, key=_SEVERITY.__getitem__), reasons=reasons)


def evaluate_local_command(
    command: str,
    cwd: str,
    grants: Optional[List[Grant]] = None,
    policy: Optional[Policy] = None,
    *,
    workspace_root: str = "/workspace",
    platform: str = "posix",
) -> EvalResult:
    grants, policy = grants or [], policy or Policy()
    reasons, decisions = [], [ALLOW]

    if has_write_intent(command, platform):
        d = _DISPOSITION_TO_DECISION[policy.workspace_write]
        decisions.append(d)
        if d != ALLOW:
            reasons.append("workspace write intent")

    write_paths = write_targets(command, cwd, platform)
    write_path_set = set(write_paths)
    # Every path is held against every grant: resolve each grant once per command.
    identity = functools.cache(canonical)
    for path in dict.fromkeys([*mentioned_paths(command, cwd, platform), *write_paths]):
        path_result = evaluate_local_path(
            path, intent=WRITE if path in write_path_set else READ,
            grants=grants, policy=policy, workspace_root=workspace_root, platform=platform,
            identity=identity,
        )
        decisions.append(path_result.decision)
        reasons.extend(path_result.reasons)

    system_write_detected = any(is_system_write_path(path, platform) for path in write_paths)
    if system_write_detected:
        decisions.append(_DISPOSITION_TO_DECISION[policy.disposition_for(SYSTEM_WRITE)])
        reasons.append(f"{DANGER_REASON_PREFIX}{SYSTEM_WRITE}")

    for category in dangerous_categories(command, platform):
        if not (system_write_detected and category == SYSTEM_WRITE):
            decisions.append(_DISPOSITION_TO_DECISION[policy.disposition_for(category)])
            reasons.append(f"{DANGER_REASON_PREFIX}{category}")

    return EvalResult(
        decision=max(decisions, key=_SEVERITY.__getitem__),
        reasons=list(dict.fromkeys(reasons)),
        write_paths=write_paths,
    )

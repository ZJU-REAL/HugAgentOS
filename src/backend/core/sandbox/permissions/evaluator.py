"""Local-mode execution policy gate (defense-in-depth command/path classifier)."""

from __future__ import annotations

from typing import List, Optional

from core.sandbox.constants import (
    ALLOW, CONFIRM, DANGER_REASON_PREFIX, DENY, OUT_OF_SCOPE_WRITE, READ, SYSTEM_WRITE, WRITE,
)
from core.sandbox.permissions.models import EvalResult, Grant, Policy
from core.sandbox.permissions.paths import _canonical, _is_system_write_path, _is_under
from core.sandbox.permissions.shell import (
    _POSIX_DANGER, _WINDOWS_DANGER, _extract_target_paths, _extract_write_target_paths, _has_write_intent,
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
) -> EvalResult:
    if intent not in (READ, WRITE):
        raise ValueError(f"unsupported local path intent: {intent}")
    grants, policy = grants or [], policy or Policy()
    resolved, workspace = _canonical(path, platform), _canonical(workspace_root, platform)
    decisions, reasons = [ALLOW], []

    if intent == WRITE:
        write_decision = _DISPOSITION_TO_DECISION[policy.workspace_write]
        decisions.append(write_decision)
        if write_decision != ALLOW:
            reasons.append(f"write intent: {resolved}")
        if _is_system_write_path(resolved, platform):
            system_decision = _DISPOSITION_TO_DECISION[policy.disposition_for(SYSTEM_WRITE)]
            decisions.append(system_decision)
            if system_decision != ALLOW:
                reasons.append(f"danger:{SYSTEM_WRITE}")

    if _is_under(resolved, workspace, platform):
        scope_decision = ALLOW
    else:
        matching = [g for g in grants if _is_under(resolved, _canonical(g.path, platform), platform)]
        if matching and (intent == READ or any(g.mode == "readwrite" for g in matching)):
            scope_decision = ALLOW
        else:
            scope_decision = _DISPOSITION_TO_DECISION[policy.out_of_scope]
            if scope_decision != ALLOW:
                reasons.append(f"{'read-only grant write' if matching else 'out-of-scope path'}: {resolved}")
                if intent == WRITE:
                    reasons.append(f"{DANGER_REASON_PREFIX}{OUT_OF_SCOPE_WRITE}")
    decisions.append(scope_decision)
    return EvalResult(decision=max(decisions, key=lambda d: _SEVERITY[d]), reasons=reasons)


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

    if _has_write_intent(command, platform):
        d = _DISPOSITION_TO_DECISION[policy.workspace_write]
        decisions.append(d)
        if d != ALLOW:
            reasons.append("workspace write intent")

    write_paths = _extract_write_target_paths(command, cwd, platform)
    write_path_set = set(write_paths)
    for path in dict.fromkeys([*_extract_target_paths(command, cwd, platform), *write_paths]):
        path_result = evaluate_local_path(
            path, intent=WRITE if path in write_path_set else READ,
            grants=grants, policy=policy, workspace_root=workspace_root, platform=platform,
        )
        decisions.append(path_result.decision)
        reasons.extend(path_result.reasons)

    system_write_detected = any(_is_system_write_path(path, platform) for path in write_paths)
    if system_write_detected:
        decisions.append(_DISPOSITION_TO_DECISION[policy.disposition_for(SYSTEM_WRITE)])
        reasons.append(f"danger:{SYSTEM_WRITE}")

    seen_categories = {SYSTEM_WRITE} if system_write_detected else set()
    for category, pattern in (_WINDOWS_DANGER if platform == "windows" else _POSIX_DANGER):
        if category not in seen_categories and pattern.search(command):
            seen_categories.add(category)
            decisions.append(_DISPOSITION_TO_DECISION[policy.disposition_for(category)])
            reasons.append(f"danger:{category}")

    return EvalResult(
        decision=max(decisions, key=lambda d: _SEVERITY[d]),
        reasons=list(dict.fromkeys(reasons)),
        write_paths=write_paths,
    )

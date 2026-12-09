"""Best-effort desktop read preparation after an account manifest finishes syncing.

No agent, model call or task is created here. Execution still owns the live
permission and fresh integrity gate; these caches only avoid first-use work.
"""

from __future__ import annotations
from features.desktop.capabilities import skill_account
from features.desktop.capabilities import skills

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

logger = logging.getLogger(__name__)

# Package revisions already read in this process, per local user. Revisions are
# immutable, so one full read per process is enough to warm the OS cache and the
# stat-signature hash cache; later sync passes only read newly prepared revisions.
# Execution still runs its own fresh integrity check.
_warm_lock = threading.Lock()
_warmed: set = set()


def warmup_current_account(state):
    from features.desktop.capabilities import skills, registry, store
    from features.desktop.capabilities.dependency import component_hash, skill_definition
    from core.capabilities.identity_rules import LOCAL_PROFILE, BUILTIN_PROFILE
    from features.desktop.capabilities.paths import capabilities_enabled
    from features.desktop.bridge.identity import get_state, state_fingerprint as _state_fingerprint

    if os.name != "nt" or not capabilities_enabled():
        return
    started = time.perf_counter_ns()
    identity = _state_fingerprint(state)

    def current():
        return identity == _state_fingerprint(get_state())

    if not current():
        return
    user_id = skill_account.current_local_user_id()
    profile = skill_account.current_account_profile()
    if not user_id or not profile or not skill_account.account_authorized_for(user_id):
        return

    def warm_key(row):
        return (user_id, row.kind, row.profile_id, row.key, row.resolved_revision)

    with _warm_lock:
        done = set(_warmed)
    rows = [
        row
        for row in registry.list_installations()
        if row.kind in ("skill", "plugin", "agent")
        and row.ready
        and row.enabled
        and row.profile_id in (LOCAL_PROFILE, BUILTIN_PROFILE, profile)
        and (not row.payload.get("owner_user_id") or str(row.payload["owner_user_id"]) == user_id)
        and warm_key(row) not in done
    ]
    if not rows:
        return

    def read(row):
        if not current():
            return
        component = store.get(row.kind, row.profile_id, row.key, row.resolved_revision)
        if component is not None:
            component_hash(component, fresh=True)
            if row.kind == "skill":
                skill_definition(component.path)
            with _warm_lock:
                _warmed.add(warm_key(row))

    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="cap-startup-read") as pool:
        futures = [pool.submit(copy_context().run, read, row) for row in rows]
        for future in futures:
            future.result()
    if current():
        skills.resolve_for_user(user_id)
        logger.info(
            "[caps] startup reads ready: %d packages, %.3fms",
            len(rows),
            (time.perf_counter_ns() - started) / 1e6,
        )


def reset_for_tests() -> None:  # pragma: no cover - 仅测试用
    with _warm_lock:
        _warmed.clear()

"""Pick the agent profile that governs a run."""
from __future__ import annotations
from core.foundation.db.revisions.capability_revision import RevisionMemo
from core.evolution.profiles import agent_profile
from typing import Any, Dict, List, Optional, Sequence, Tuple
import copy
import logging
from core.foundation.db import engine as db_engine
from core.foundation.db.models.evolution import EvolutionAgentProfile
from core.foundation.db.revisions.capability_revision import current_revision
from core.foundation.auth.tenancy import tenant_of

logger = logging.getLogger(__name__)


def scope_rank(scope: Dict[str, str], *, user_id: str, tenant_id: str) -> Optional[int]:
    """How specific this profile is to the subject, or ``None`` if it is not.

    Lower is more specific. Returning ``None`` for a profile owned by another
    subject is the whole point: it must not act as a fallback.
    """
    owner = str((scope or {}).get("user_id") or "")
    tenant = str((scope or {}).get("tenant_id") or "")
    if owner:
        return 0 if owner == user_id else None
    if tenant:
        return 1 if tenant == (tenant_id or "default") else None
    return 2


def pick_profile(
    profiles: Sequence[agent_profile.AgentProfile],
    *,
    task_type: str,
    user_id: str = "",
    tenant_id: str = "default",
) -> Optional[agent_profile.AgentProfile]:
    """The one profile that governs this run, or ``None``.

    A task-type-specific profile beats a general one at the same scope level:
    the narrower statement is the more deliberate one.
    """
    ranked: List[Tuple[int, int, agent_profile.AgentProfile]] = []
    for profile in profiles:
        if not profile.applies_to(task_type):
            continue
        rank = scope_rank(profile.scope, user_id=user_id, tenant_id=tenant_id)
        if rank is None:
            continue
        ranked.append((rank, 0 if profile.task_types else 1, profile))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (item[0], item[1]))
    return ranked[0][2]


def profile_from_row(row: Any) -> agent_profile.AgentProfile:
    """The profile a stored row describes, with the columns believed over payload.

    ``profile_id`` / ``version`` / ``task_types`` / ``scope`` exist both as columns and
    inside ``payload``, and disagree only for a row written outside the activation
    path. Reading only ``payload`` would then fail open: missing ``task_types`` means
    *every* task type and missing ``scope`` means *every* subject.

    The two narrowing fields take whichever side is non-empty, since an empty column
    against a populated payload is the same widening failure. When both are populated
    and disagree the column wins (the activation uniqueness check and the console read
    it) and the disagreement is logged.
    """
    raw = dict(row.payload or {})

    raw["profile_id"] = row.profile_id
    raw["version"] = row.version

    col_types = [str(t) for t in (row.task_types or [])]
    payload_types = [str(t) for t in (raw.get("task_types") or [])]
    if col_types and payload_types and set(col_types) != set(payload_types):
        logger.warning(
            "[agent-profile] %s: task_types column %s != payload %s, using column",
            row.profile_id, col_types, payload_types,
        )
    raw["task_types"] = col_types or payload_types

    col_scope = dict(row.scope or {})
    payload_scope = dict(raw.get("scope") or {})
    if col_scope and payload_scope and col_scope != payload_scope:
        logger.warning(
            "[agent-profile] %s: scope column %s != payload %s, using column",
            row.profile_id, col_scope, payload_scope,
        )
    raw["scope"] = col_scope or payload_scope

    return agent_profile.AgentProfile.from_dict(raw)


def _load_active_profiles() -> Tuple[Tuple[agent_profile.AgentProfile, Tuple[bool, List[str]]], ...]:
    """Every active profile, parsed and validated once, newest first."""

    with db_engine.SessionLocal() as db:
        rows = (
            db.query(EvolutionAgentProfile)
            .filter(EvolutionAgentProfile.is_active.is_(True))
            .order_by(EvolutionAgentProfile.updated_at.desc())
            .all()
        )
        profiles = [profile_from_row(row) for row in rows]
    return tuple((profile, agent_profile.validate_profile(profile)) for profile in profiles)


def _active_profiles() -> Tuple[Tuple[agent_profile.AgentProfile, Tuple[bool, List[str]]], ...]:
    """The active profiles for the current capability revision.

    Every write to ``evolution_agent_profiles`` moves that revision in its own
    transaction (a watched table of :mod:`core.foundation.db.revisions.capability_revision`), so a published or
    disabled profile governs the next run in every worker without each run
    reading and re-validating every row.
    """

    return _ACTIVE.get(current_revision(), None, _load_active_profiles)


def _needs_tenant(profiles: Sequence[agent_profile.AgentProfile], task_type: str) -> bool:
    """Whether a candidate is scoped to a tenant only, so the subject's tenant matters."""
    return any(
        profile.applies_to(task_type)
        and str((profile.scope or {}).get("tenant_id") or "")
        and not str((profile.scope or {}).get("user_id") or "")
        for profile in profiles
    )


def load_active_profile(
    *,
    task_type: str = "chat",
    user_id: str = "",
    tenant_id: Optional[str] = None,
) -> agent_profile.AgentProfile:
    """The profile in force for this run.

    Current on every call: published or disabled profiles take effect on the next
    run in every replica (see :func:`_active_profiles`). ``tenant_id`` defaults to
    the subject's own tenant, looked up only when a tenant-scoped profile could
    apply.
    """
    try:
        validated = _active_profiles()
        profiles = [profile for profile, _ in validated]
        scope = {"user_id": user_id}
        if tenant_id is not None:
            scope["tenant_id"] = tenant_id
        elif _needs_tenant(profiles, task_type):
            # Without a tenant-scoped candidate the tenant cannot change the pick.

            scope["tenant_id"] = tenant_of(user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[agent-profile] load failed, using built-in: %s", exc)
        return agent_profile.builtin_profile()

    chosen = pick_profile(profiles, task_type=task_type, **scope)
    if chosen is None:
        return agent_profile.builtin_profile()
    ok, problems = next(verdict for profile, verdict in validated if profile is chosen)
    if not ok:
        # Applying it partially would run a configuration nobody reviewed.
        logger.warning(
            "[agent-profile] stored profile %s rejected at load: %s",
            chosen.profile_id,
            problems,
        )
        return agent_profile.builtin_profile()
    return copy.deepcopy(chosen)


# The validated active profiles, one entry per capability revision.
_ACTIVE: RevisionMemo[Tuple[Tuple[agent_profile.AgentProfile, Tuple[bool, List[str]]], ...]] = RevisionMemo()

"""Where a skill lives: object-storage keys and sandbox paths, defined once.

Published files are the latest version of each skill; the database keeps its
history. Shared skills sit under one prefix, a user's private skills under that
user's prefix, so a sandbox mounts exactly the two prefixes its user may read.
Markers record what was published and are never mounted.
"""
from __future__ import annotations

import re

from core.foundation.config.environment import deployment_environment
from core.workspace.files.constants import SKILL_OWN_MOUNT, SKILL_SHARED_MOUNT
from core.workspace.sandbox.path_rules.paths import safe_user_id

SHARED_SCOPE = "shared"

_ENVIRONMENT = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _environment() -> str:
    value = deployment_environment()
    if not _ENVIRONMENT.fullmatch(value or ""):
        raise ValueError("Invalid ENVIRONMENT for skill storage")
    return value


def owner_id(owner: str) -> str:
    if not safe_user_id(owner) or owner in (".", ".."):
        raise ValueError(f"Invalid skill owner: {owner!r}")
    return owner


def root() -> str:
    return f"{_environment()}/skills/"


def scope(owner: str | None) -> str:
    return SHARED_SCOPE if not owner else f"users/{owner_id(owner)}"


def owner_of(scope_name: str) -> str | None:
    return None if scope_name == SHARED_SCOPE else scope_name.split("/", 1)[1]


def scope_prefix(owner: str | None) -> str:
    return f"{root()}{scope(owner)}/"


def skill_prefix(skill_id: str, owner: str | None) -> str:
    return f"{scope_prefix(owner)}{skill_id}/"


def markers_prefix() -> str:
    return f"{root()}.markers/"


def marker_key(skill_id: str) -> str:
    return f"{markers_prefix()}{skill_id}.json"


def sandbox_target(skill_id: str, owner: str | None) -> str:
    """The mounted directory a view link ``/workspace/skills/<id>`` points at."""
    return f"{SKILL_SHARED_MOUNT if not owner else SKILL_OWN_MOUNT}/{skill_id}"

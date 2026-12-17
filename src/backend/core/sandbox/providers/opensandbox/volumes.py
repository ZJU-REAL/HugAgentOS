"""Ownership and layout metadata for OpenSandbox instances."""

from __future__ import annotations

from typing import Optional

from core.sandbox.sessions.metadata import USER_ID_METADATA_KEY
from core.sandbox.workspace.identity import safe_user_id
from core.sandbox.constants import (
    METADATA_OWNER_KEY,
    METADATA_OWNER_VALUE,
    METADATA_POOL_KIND_KEY,
    METADATA_SKILLS_LAYOUT_KEY,
    METADATA_SKILLS_LAYOUT_VALUE,
)


def _pool_metadata(kind: str, user_id: Optional[str] = None) -> dict[str, str]:
    md = {
        METADATA_OWNER_KEY: METADATA_OWNER_VALUE,
        METADATA_POOL_KIND_KEY: kind,
    }
    if user_id and kind == "jupyter":
        safe = safe_user_id(user_id)
        if safe:
            md[USER_ID_METADATA_KEY] = safe
            md[METADATA_SKILLS_LAYOUT_KEY] = METADATA_SKILLS_LAYOUT_VALUE
    return md

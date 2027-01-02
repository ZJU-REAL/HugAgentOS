"""Whether the CE bootstrap owner still has to finish web onboarding."""
from __future__ import annotations
from typing import Any, Dict, Optional
from core.foundation.config.settings import settings
from core.foundation.auth.constants import CE_ONBOARDING_VERSION

def completed_onboarding_version(metadata: Dict[str, Any]) -> int:
    try:
        return int(metadata.get("onboarding_completed_version") or 0)
    except (TypeError, ValueError):
        return 0


def ce_onboarding_required(metadata: Optional[Dict[str, Any]]) -> bool:
    """Return whether the CE bootstrap owner must finish the current Web setup flow."""
    if settings.edition.edition != "ce":
        return False
    meta = metadata or {}
    return (
        bool(meta.get("onboarding_required"))
        and completed_onboarding_version(meta) < CE_ONBOARDING_VERSION
    )


def signs_in_with_own_password(metadata: Optional[Dict[str, Any]]) -> bool:
    """Return whether a local account's password belongs to the user.

    Registered, admin-created and CE bootstrap accounts sign in with their own password.
    OA/SSO-provisioned accounts and the desktop bridge identity also have a local_users row,
    but its password is a random secret nobody knows, so they cannot change it here.
    """
    return (metadata or {}).get("auth_source") in (None, "", "local")

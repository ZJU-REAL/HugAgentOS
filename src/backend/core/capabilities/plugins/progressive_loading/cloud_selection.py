"""Match saved plugin tokens to the installations of the signed-in cloud account."""

from __future__ import annotations

from core.capabilities.constants import BUILTIN_PROFILE, LOCAL_PROFILE
from core.foundation.harness.capability_errors import NameConflict, PermissionDenied
from core.foundation.harness.registry import host_identity, run_capabilities
from core.foundation.harness.registry.device_catalog import account_plugin_installations


def cloud_sticky_selection(tokens, *, user_id, allow_aliases=False, unavailable_out=None):
    """Keep saved cloud selections tied to their exact account and installation."""

    if not run_capabilities.has_run_capabilities():
        return []
    profile = host_identity.current_account_profile()
    authorized = host_identity.account_authorized_for(user_id)
    rows = account_plugin_installations(user_id) if profile and authorized else []
    result = []
    for token in tokens:
        parts = str(token).split(":", 2)
        scoped = (
            len(parts) == 3
            and parts[0] == "plugin"
            and parts[1] not in (LOCAL_PROFILE, BUILTIN_PROFILE)
        )
        if scoped and (not authorized or parts[1] != profile):
            raise PermissionDenied("saved plugin belongs to another cloud account")
        matches = [
            row
            for row in rows
            if token == row.install_id
            or (allow_aliases and token in (row.key, row.payload.get("cloud_install_id")))
        ]
        if len(matches) > 1:
            raise NameConflict("choose the saved plugin source")
        if not matches:
            if scoped:
                if unavailable_out is not None:
                    unavailable_out.append(token)
                    continue
                raise PermissionDenied("saved plugin is no longer authorized")
            continue
        row = matches[0]
        if (
            not row.ready
            or not row.enabled
            or row.payload.get("owner_user_id") not in (None, user_id)
        ):
            if unavailable_out is not None and row.payload.get("owner_user_id") in (None, user_id):
                unavailable_out.append(token)
                continue
            raise PermissionDenied("saved plugin is disabled or unavailable")
        result.append(row)
    return result

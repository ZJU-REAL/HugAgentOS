"""Live project authorization for tools; team bytes never use a personal mirror."""

from __future__ import annotations


def resolve_scope_verdict(scope, actor):
    """This moment's scope verdict, read from the database (blocking)."""
    from core.projects.source import read_scope_access, scope_verdict

    return scope_verdict(scope, actor, read_scope_access(scope, actor))


def current_scope_error(scope, actor, *, write=False):
    """The tool error for this call's project scope, or None.

    A governed tool runs under a permission ticket whose dispatch already
    checked the scope off the event loop, immediately before this call; the
    tool reads that verdict. Only a call without one checks the database here.
    """
    if not scope:
        return None
    from core.sandbox.permissions.dispatch_models import CURRENT_PERMISSION_TICKET

    ticket = CURRENT_PERMISSION_TICKET.get()
    verdict = ticket.project_scope if ticket is not None and ticket.active else None
    if verdict is None or not verdict.covers(scope, actor):
        verdict = resolve_scope_verdict(scope, actor)
    return verdict.error(write=write)

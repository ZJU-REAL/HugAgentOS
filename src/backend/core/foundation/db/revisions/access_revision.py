"""Cross-worker revision for access grants: who may use which project, chat and capability.

Running agents keep the authorization they were assembled with and only compare
this revision before each tool call. Every ORM write that can revoke a grant
moves one revision row at its own commit (:mod:`core.foundation.db.revisions.revision_commit`), so
the next comparison in any worker sees it. Writes that cannot change a grant —
chat titles, sequence counters, activity timestamps, new chats — leave it alone,
so busy conversations do not invalidate each other's authorization.

Admin skill and MCP rows are watched here as well as by the capability revision:
that one is observed at most once a second per process, while revoking a skill or
connector must reach the next tool call in every worker.

The watch registers with the model package (:mod:`core.foundation.db.models.admin`), so
every process that can write these tables moves the revision.

The token is deployment-wide on purpose: grant writes are rare next to tool
calls, a token per user or project would add a read per tool call, and grants
that span users (team membership, admin switches) would have to move many tokens.
"""

from __future__ import annotations

from core.foundation.db.revisions import config_revision, revision_commit
from core.foundation.db.revisions.revision_commit import Watch
from sqlalchemy.engine import Connection

_REVISION_KEY = "access_grant_revision"
_UPDATED_BY = "access_grants"

revision_commit.watch(
    _REVISION_KEY,
    _UPDATED_BY,
    {
        # Project access: kind, owner, team, visibility, linked space, local path, deletion.
        "projects": Watch(
            ignored=frozenset(
                {
                    "name",
                    "description",
                    "instructions",
                    "icon_color",
                    "pinned",
                    "created_at",
                    "updated_at",
                    "last_activity_at",
                }
            )
        ),
        "project_members": Watch(),
        "teams": Watch(),
        "team_members": Watch(),
        # A chat's owner, project binding and deletion. Credential scopes are fixed
        # when an API chat is created, and a new chat narrows nothing.
        "chat_sessions": Watch(
            columns=frozenset({"user_id", "project_id", "deleted_at"}), inserts=False
        ),
        # Account settings: approval preset and switched-off built-in agents.
        "users_shadow": Watch(columns=frozenset({"metadata", "extra_data"}), inserts=False),
        "user_agents": Watch(),
        # Skills and connectors: ownership, global switches, dependency readiness.
        "admin_skills": Watch(),
        "admin_mcp_servers": Watch(),
        "installed_plugins": Watch(),
        "mcp_market_installations": Watch(),
        # Desktop capability registry (account-projected skills, agents, plugins).
        "device_capability_installations": Watch(),
        "device_capability_name_preferences": Watch(),
        "device_capability_components": Watch(),
    },
)


def read_revision(db) -> str:
    """Current token ("" before the first bump). ``db`` is a Session or Connection."""
    return config_revision.read_revision(db, _REVISION_KEY)


def bump_now(connection: Connection) -> None:
    """Move the revision in ``connection``'s transaction right away, for raw SQL
    writers of a watched table (the watch only sees the ORM). Call it after the
    writes, right before the commit."""
    config_revision.bump_revision(connection, _REVISION_KEY, _UPDATED_BY)

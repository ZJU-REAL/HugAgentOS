"""Private validators derived from the current authorized projection, not a second truth."""

import hashlib
import json
import threading
import time

from sqlalchemy import or_, select

from features.workbench import catalog
from features.workbench.constants import EXTERNAL_PREFIX, RECEIPT
from features.workbench.coordination import records
from core.foundation.config.local_mode import local_mode_enabled
from core.foundation.db.revisions import access_revision
from core.foundation.db.revisions import capability_revision
from core.foundation.db.models import ContentBlock

_WATCHED_ROWS = ("app_config", "page_config", "workbench_policy", "workbench_origin_identity", RECEIPT)
_TOKEN_SECONDS = 1.0
_token_lock = threading.Lock()
_observed = {}

def snapshot(db, user_id):
    projection = catalog.directory(db, user_id)
    scope = "local" if local_mode_enabled() else "cloud"
    visible = {item["applicationKey"] for item in projection["items"]}
    auth_revisions = sorted(
        (row.id, row.payload.get("revision", 0))
        for row in records(db, "workbench_external_auth:")
        if row.id.removeprefix("workbench_external_auth:") in visible
    )
    encoded = json.dumps(
        [user_id, scope, projection, auth_revisions],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()
    revision = hashlib.sha256(encoded).hexdigest()
    return {**projection, "revision": revision}, scope

def change_token(db):
    """Moves with nearly every write that can change somebody's directory.

    Accounts, teams, plugins, skills and connectors move the two revision rows at their commit;
    policy, external links and their sign-in settings are rows here. It names no user, so all
    waiting pages of a process share one read a second. What it does not cover (a role's
    permissions, package files) is found by the full check the caller still makes regularly.
    """
    bind = id(db.get_bind())
    with _token_lock:
        checked_at, seen, token = _observed.get("token", (0.0, None, None))
        now = time.monotonic()
        if seen == bind and now - checked_at < _TOKEN_SECONDS:
            return token
        rows = db.execute(
            select(ContentBlock.id, ContentBlock.updated_at)
            .where(
                or_(
                    ContentBlock.id.in_(_WATCHED_ROWS),
                    ContentBlock.id.startswith(EXTERNAL_PREFIX, autoescape=True),
                    ContentBlock.id.startswith("workbench_external_auth:", autoescape=True),
                )
            )
            .order_by(ContentBlock.id)
        ).all()
        token = (
            access_revision.read_revision(db),
            capability_revision.read_revision(db),
            tuple(map(tuple, rows)),
        )
        _observed["token"] = (now, bind, token)
        return token

def matches(header, revision):
    return (header or "").strip() == "*" or any(
        value.strip().removeprefix("W/") == '"' + revision + '"'
        for value in (header or "").split(",")
    )

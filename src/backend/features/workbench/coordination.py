"""ContentBlock coordination: transaction locks, revision compare-and-swap, key-prefix reads.

Locks separate shared configuration from per-user runtime writes.
"""

from hashlib import sha256

from core.foundation.db.models import ContentBlock
from core.foundation.infra.time import utc_now
from sqlalchemy import text, update
from sqlalchemy.dialects.sqlite import insert

_NAMESPACE = "workbench:configuration"

def _key(value):
    return int.from_bytes(sha256(value.encode()).digest()[:8], "big", signed=True)

def _sqlite(db, scope):
    now = utc_now()
    db.execute(
        insert(ContentBlock)
        .values(
            id="workbench_lock:" + sha256(scope.encode()).hexdigest(), payload={}, updated_at=now
        )
        .on_conflict_do_update(index_elements=[ContentBlock.id], set_={"updated_at": now})
    )

def configuration(db):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _key(_NAMESPACE)})
    else:
        _sqlite(db, _NAMESPACE)

def runtime(db, user_id):
    if not user_id:
        raise ValueError("Runtime coordination requires an owner")
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": _key(_NAMESPACE)})
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _key("workbench:user:" + user_id)})
    else:
        _sqlite(db, "workbench:user:" + user_id)

def replace_revision(db, row_id, revision, value, actor, now):
    """Compare-and-swap on the stored payload revision; False when another writer won."""
    return db.execute(
        update(ContentBlock)
        .where(ContentBlock.id == row_id, ContentBlock.payload["revision"].as_integer() == revision)
        .values(payload=value, updated_by=actor, updated_at=now)
        .execution_options(synchronize_session=False)
    ).rowcount == 1

def records(db, prefix, *conditions):
    return db.query(ContentBlock).filter(ContentBlock.id.startswith(prefix, autoescape=True), *conditions).all()

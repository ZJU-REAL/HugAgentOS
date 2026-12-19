"""The one way to write a skill row.

Every writer (admin console, self-service, marketplace, plugins, distillation,
evolution, desktop work copies) goes through these functions. They only change
the session: the caller commits. On commit, ``store.hooks`` publishes the skill
to object storage and the capability revision moves, so no writer refreshes or
publishes anything itself; ``changed`` refreshes this process's caches and
tells in-process listeners (prompt cache, personal agent).
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

_JSON_COLUMNS = ("tags", "allowed_tools", "extra_files", "dependencies")


def _model():
    from core.db.models import AdminSkill

    return AdminSkill


def get_row(db: Session, skill_id: str):
    AdminSkill = _model()
    return db.query(AdminSkill).filter(AdminSkill.skill_id == skill_id).first()


def check_owner(row, owner: Optional[str], *, rename_hint: bool = False) -> None:
    """Refuse to overwrite a skill that belongs to someone else: a public skill
    only by a public write, a private one only by its owner."""
    if row is None or row.owner_user_id == owner:
        return
    if row.owner_user_id is None:
        hint = "，请改名" if rename_hint else ""
        raise HTTPException(status_code=409, detail=f"技能 id 「{row.skill_id}」与公共技能冲突{hint}")
    raise HTTPException(status_code=409, detail=f"技能 id 「{row.skill_id}」已被占用")


def put(db: Session, skill_id: str, *, owner: Optional[str], fields: dict[str, Any],
        check: bool = True, rename_hint: bool = False) -> tuple[Any, str]:
    """Insert or update a skill row; returns ``(row, "installed" | "updated")``.

    ``fields`` are column values; JSON columns are flagged so a value mutated in
    place is still written. ``owner`` is checked against an existing row unless
    ``check`` is off (a caller that has already decided, e.g. a plugin reinstall).
    """
    from core.infra.time import utc_now

    AdminSkill = _model()
    now = utc_now()
    row = get_row(db, skill_id)
    if check:
        check_owner(row, owner, rename_hint=rename_hint)
    values = dict(fields)
    values.setdefault("owner_user_id", owner)
    values["updated_at"] = now
    if row is None:
        row = AdminSkill(skill_id=skill_id, created_at=now, **values)
        db.add(row)
        return row, "installed"
    for key, value in values.items():
        setattr(row, key, value)
    for column in _JSON_COLUMNS:
        if column in values:
            flag_modified(row, column)
    return row, "updated"


def set_files(row, *, write: Optional[dict[str, str]] = None, remove: Iterable[str] = ()) -> None:
    """Add, replace or remove attachments of a skill row (``SKILL.md`` is ``skill_content``)."""
    from core.infra.time import utc_now

    files = dict(row.extra_files or {})
    files.update(write or {})
    for name in remove:
        files.pop(name, None)
    row.extra_files = files
    row.updated_at = utc_now()
    flag_modified(row, "extra_files")


def set_enabled(rows: Iterable[Any], enabled: bool) -> int:
    """Enable or disable rows one by one, so every write passes the session hooks."""
    count = 0
    for row in rows:
        if bool(row.is_enabled) != bool(enabled):
            row.is_enabled = bool(enabled)
            count += 1
    return count


def delete(db: Session, rows: Iterable[Any]) -> list[str]:
    """Delete rows one by one (never a bulk statement), returning their ids."""
    ids = []
    for row in rows:
        ids.append(row.skill_id)
        db.delete(row)
    return ids


def rewritten(db: Session, skill_ids: Iterable[str]) -> None:
    """Before commit, for rows rewritten with Core statements (``Connection.execute``).

    The session hooks only see ORM writes. This bumps the capability revision in
    the caller's transaction (other workers refresh) and queues the ids, so
    ``store.hooks`` publishes them once that transaction commits.
    """
    from core.capabilities.skills.store import hooks
    from core.db import capability_revision

    ids = {str(skill_id) for skill_id in skill_ids if skill_id}
    if not ids:
        return
    capability_revision.mark_on_commit(db)
    hooks.queue(db, ids)


def changed(deleted: Iterable[str] = ()) -> None:
    """After a commit: refresh this process's caches and drop the local copies of
    deleted skills. Other processes follow the capability revision."""
    from core.capabilities.skills.config import purge_skill_sandbox_files
    from core.capabilities.skills.management import refresh_skill_caches

    for skill_id in deleted:
        try:
            purge_skill_sandbox_files(skill_id)
        except Exception:  # noqa: BLE001 - the next sync of the local folders prunes it
            pass
    refresh_skill_caches()

"""Row storage for the prompt version pool (prompt_pool_versions / active / kinds)."""

from __future__ import annotations

import copy
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional

import sqlalchemy as sa
from core.agent.prompt_pool.merge import merge_version
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import PromptPoolActive, PromptPoolKind, PromptPoolVersion
from core.foundation.db.revisions import capability_revision
from core.foundation.db.upgrades import prompt_pool_upgrade
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

_V = PromptPoolVersion.__table__
_A = PromptPoolActive.__table__
_K = PromptPoolKind.__table__

MUTATE_ATTEMPTS = 8
_ACTIVE_DELETE_ERR = "cannot delete the currently active version; activate another first"


class PromptVersionConflict(Exception):
    def __init__(self, kind: str, version_id: str, current: Optional[Dict[str, Any]]):
        self.kind, self.version_id, self.current = kind, version_id, current
        super().__init__(f"prompt version changed since it was loaded: {kind}/{version_id}")


class PromptVersionExists(Exception):
    pass


class PromptVersionActive(ValueError):
    pass


@contextmanager
def _session(db: Optional[Session]) -> Iterator[Session]:
    if db is not None:
        yield db
        return
    own = SessionLocal()
    try:
        yield own
    finally:
        own.close()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def clone(obj: Any) -> Any:
    return copy.deepcopy(obj)


def _row_to_version(row: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "id": row["version_id"],
        "kind": row["kind"],
        "name": row["name"],
        "description": row["description"] or "",
        "parts": clone(row["parts"] or []),
        "revision": row["revision"],
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
        "updated_by": row["updated_by"],
    }


def _version_insert_values(
    version: Mapping[str, Any], *, now: datetime, updated_by: Optional[str]
) -> Dict[str, Any]:
    """Row of a new version given as ``{kind, id, name, description, parts}``.

    ``seeded_part_ids`` is written only when ``version`` names it.
    """
    values: Dict[str, Any] = {
        "kind": version["kind"],
        "version_id": version["id"],
        "name": version.get("name") or version["id"],
        "description": version.get("description") or "",
        "parts": clone(version.get("parts") or []),
        "revision": 1,
        "created_at": now,
        "updated_at": now,
        "updated_by": updated_by,
    }
    if "seeded_part_ids" in version:
        values["seeded_part_ids"] = version["seeded_part_ids"]
    return values


def _lock_version(s: Session, kind: str, version_id: str):
    return (
        s.execute(
            sa.select(_V).where(_V.c.kind == kind, _V.c.version_id == version_id).with_for_update()
        )
        .mappings()
        .first()
    )


def get_version(
    kind: str, version_id: str, db: Optional[Session] = None
) -> Optional[Dict[str, Any]]:
    with _session(db) as s:
        row = (
            s.execute(sa.select(_V).where(_V.c.kind == kind, _V.c.version_id == version_id))
            .mappings()
            .first()
        )
        return _row_to_version(row) if row is not None else None


def list_versions(kind: Optional[str] = None, db: Optional[Session] = None) -> List[Dict[str, Any]]:
    with _session(db) as s:
        stmt = sa.select(_V).order_by(_V.c.kind, _V.c.created_at, _V.c.version_id)
        if kind:
            stmt = stmt.where(_V.c.kind == kind)
        return [_row_to_version(r) for r in s.execute(stmt).mappings()]


def active_map(db: Optional[Session] = None) -> Dict[str, str]:
    with _session(db) as s:
        return {r.kind: r.version_id for r in s.execute(sa.select(_A.c.kind, _A.c.version_id))}


def get_active_version(kind: str, db: Optional[Session] = None) -> Optional[Dict[str, Any]]:
    with _session(db) as s:
        row = (
            s.execute(
                sa.select(_V)
                .join(_A, sa.and_(_A.c.kind == _V.c.kind, _A.c.version_id == _V.c.version_id))
                .where(_A.c.kind == kind)
            )
            .mappings()
            .first()
        )
        return _row_to_version(row) if row is not None else None


def list_custom_kinds(db: Optional[Session] = None) -> List[Dict[str, str]]:
    with _session(db) as s:
        return [
            {"key": r.key, "label": r.label}
            for r in s.execute(sa.select(_K.c.key, _K.c.label).order_by(_K.c.created_at, _K.c.key))
        ]


def custom_kind_exists(key: str, db: Optional[Session] = None) -> bool:
    with _session(db) as s:
        return s.execute(sa.select(_K.c.key).where(_K.c.key == key)).first() is not None


def insert_version(
    version: Dict[str, Any], *, db: Optional[Session] = None, updated_by: str = "system"
) -> Dict[str, Any]:
    seeded = {"seeded_part_ids": version.get("seeded_part_ids")}
    values = _version_insert_values({**version, **seeded}, now=_now(), updated_by=updated_by)
    with _session(db) as s:
        try:
            s.execute(_V.insert().values(**values))
            s.commit()
        except IntegrityError as exc:
            s.rollback()
            raise PromptVersionExists(f"{version['kind']}/{version['id']}") from exc
        return _row_to_version(values)


def insert_version_if_absent(
    version: Dict[str, Any], *, db: Optional[Session] = None, updated_by: str = "system"
) -> bool:
    try:
        insert_version(version, db=db, updated_by=updated_by)
        return True
    except PromptVersionExists:
        return False


def update_version(
    kind: str,
    version_id: str,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    parts: Optional[List[Dict[str, Any]]] = None,
    expected_revision: Optional[int] = None,
    db: Optional[Session] = None,
    updated_by: str = "admin",
) -> Dict[str, Any]:
    values: Dict[str, Any] = {
        "revision": _V.c.revision + 1,
        "updated_at": _now(),
        "updated_by": updated_by,
    }
    if name is not None:
        values["name"] = name
    if description is not None:
        values["description"] = description
    if parts is not None:
        values["parts"] = clone(parts)
    where = [_V.c.kind == kind, _V.c.version_id == version_id]
    if expected_revision is not None:
        where.append(_V.c.revision == int(expected_revision))
    with _session(db) as s:
        if s.execute(_V.update().where(*where).values(**values)).rowcount != 1:
            s.rollback()
            current = get_version(kind, version_id, db=s)
            if current is None and expected_revision is None:
                raise KeyError(f"version not found: {kind}/{version_id}")
            raise PromptVersionConflict(kind, version_id, current)
        s.commit()
        saved = get_version(kind, version_id, db=s)
        assert saved is not None
        return saved


def mutate_parts(
    kind: str,
    version_id: str,
    mutate: Callable[[List[Dict[str, Any]]], Optional[List[Dict[str, Any]]]],
    *,
    db: Optional[Session] = None,
    updated_by: str = "admin",
) -> Optional[Dict[str, Any]]:
    with _session(db) as s:
        for _ in range(MUTATE_ATTEMPTS):
            if (row := _lock_version(s, kind, version_id)) is None:
                s.commit()
                return None
            current = _row_to_version(row)
            if (new_parts := mutate(clone(current["parts"]))) is None:
                s.commit()
                return current
            try:
                return update_version(
                    kind,
                    version_id,
                    parts=new_parts,
                    expected_revision=current["revision"],
                    db=s,
                    updated_by=updated_by,
                )
            except PromptVersionConflict as conflict:
                if conflict.current is None:
                    return None
        raise PromptVersionConflict(kind, version_id, get_version(kind, version_id, db=s))


def save_merged(
    kind: str,
    version_id: str,
    *,
    mine: Dict[str, Any],
    base: Optional[Dict[str, Any]] = None,
    expected_revision: Optional[int] = None,
    db: Optional[Session] = None,
    updated_by: str = "admin",
) -> Dict[str, Any]:
    """Save ``mine`` over the stored version, merged with what others saved since ``base``.

    Returns the saved ``version`` and what the merge did: ``merged`` (with whose save,
    ``merged_with``), ``conflicts``, the id of the ``conflict_copy`` keeping the other
    side's text, and ``recreated`` when the version had been deleted meanwhile.
    """
    with _session(db) as s:
        for _ in range(MUTATE_ATTEMPTS):
            row = _lock_version(s, kind, version_id)
            if row is not None:
                current = _row_to_version(row)
                stale = expected_revision is not None and (
                    int(expected_revision) != current["revision"]
                )
                report = _write_over(s, current, mine, base if stale else None, updated_by)
            elif expected_revision is None:
                s.rollback()
                raise KeyError(f"version not found: {kind}/{version_id}")
            else:
                report = _recreate(s, {**mine, "kind": kind, "id": version_id}, updated_by)
            if report is not None:
                return {
                    "merged": False,
                    "conflicts": [],
                    "conflict_copy": None,
                    "recreated": False,
                    "merged_with": None,
                    **report,
                    "version": get_version(kind, version_id, db=s),
                }
        raise PromptVersionConflict(kind, version_id, get_version(kind, version_id, db=s))


def _recreate(s: Session, version: Dict[str, Any], updated_by: str) -> Optional[Dict[str, Any]]:
    """Store a version deleted while it was edited; None when someone else just did."""
    try:
        s.execute(
            _V.insert().values(**_version_insert_values(version, now=_now(), updated_by=updated_by))
        )
        s.commit()
    except IntegrityError:
        s.rollback()
        return None
    return {"recreated": True}


def _write_over(
    s: Session,
    current: Dict[str, Any],
    mine: Dict[str, Any],
    base: Optional[Dict[str, Any]],
    updated_by: str,
) -> Optional[Dict[str, Any]]:
    """Update the locked ``current`` row; None when its revision moved after all.

    ``base`` is the copy ``mine`` was edited from, given when ``current`` is newer.
    """
    now = _now()
    report: Dict[str, Any] = {}
    if base is not None:
        values, report = _merge_into(s, current, mine, base, now)
    else:
        values = {
            key: clone(mine[key])
            for key in ("name", "description", "parts")
            if mine.get(key) is not None
        }
    written = s.execute(
        _V.update()
        .where(
            _V.c.kind == current["kind"],
            _V.c.version_id == current["id"],
            _V.c.revision == current["revision"],
        )
        .values(revision=_V.c.revision + 1, updated_at=now, updated_by=updated_by, **values)
    )
    if written.rowcount != 1:
        s.rollback()
        return None
    s.commit()
    return report


def _merge_into(
    s: Session, current: Dict[str, Any], mine: Dict[str, Any], base: Dict[str, Any], now: datetime
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """The merged column values and the report; the other side's text is kept if they conflict."""
    if mine.get("parts") is None:
        mine = {**mine, "parts": base.get("parts") or []}
    result = merge_version(base, mine, current)
    values: Dict[str, Any] = {"parts": sorted(result.parts, key=lambda p: p.get("sort_order") or 0)}
    if result.name is not None:
        values["name"] = result.name
    if result.description is not None:
        values["description"] = result.description
    editor = current["updated_by"]
    report = {"merged": True, "merged_with": editor, "conflicts": result.conflicts}
    if result.conflicts:
        copy = {
            **current,
            "id": f"{current['id'][:70]}-conflict-{now.strftime('%Y%m%d%H%M%S%f')}",
            "name": f"{current['name']}（冲突副本 {editor or ''}）".strip()[:255],
        }
        s.execute(_V.insert().values(**_version_insert_values(copy, now=now, updated_by=editor)))
        report["conflict_copy"] = copy["id"]
    return values, report


def backfill_parts(
    kind: str,
    version_id: str,
    fs_parts: List[Dict[str, Any]],
    *,
    db: Optional[Session] = None,
    updated_by: str = "system_seed",
) -> List[str]:
    fs_ids = [p["part_id"] for p in fs_parts]
    with _session(db) as s:
        for _ in range(MUTATE_ATTEMPTS):
            if (row := _lock_version(s, kind, version_id)) is None:
                s.commit()
                return []
            offered = set(row["seeded_part_ids"] or [])
            present = {(p.get("part_id") or "").strip() for p in row["parts"] or []}
            missing = [p for p in fs_parts if p["part_id"] not in present | offered]
            record = sorted(offered | set(fs_ids))
            if not missing and row["seeded_part_ids"] is not None and set(record) == offered:
                s.commit()
                return []
            values: Dict[str, Any] = {"seeded_part_ids": record}
            if missing:
                values.update(
                    parts=clone(list(row["parts"] or []) + missing),
                    revision=_V.c.revision + 1,
                    updated_at=_now(),
                    updated_by=updated_by,
                )
            if (
                s.execute(
                    _V.update()
                    .where(
                        _V.c.kind == kind,
                        _V.c.version_id == version_id,
                        _V.c.revision == row["revision"],
                    )
                    .values(**values)
                ).rowcount
                == 1
            ):
                s.commit()
                return [p["part_id"] for p in missing]
            s.rollback()
        return []


def set_active(
    kind: str, version_id: str, *, db: Optional[Session] = None, updated_by: str = "admin"
) -> None:
    with _session(db) as s:
        for _ in range(MUTATE_ATTEMPTS):
            if _lock_version(s, kind, version_id) is None:
                s.rollback()
                raise KeyError(f"version not found: {kind}/{version_id}")
            values = {"version_id": version_id, "updated_at": _now(), "updated_by": updated_by}
            try:
                if s.execute(_A.update().where(_A.c.kind == kind).values(**values)).rowcount == 0:
                    s.execute(_A.insert().values(kind=kind, **values))
                s.commit()
                return
            except IntegrityError:
                s.rollback()
        raise RuntimeError(f"could not activate {kind}/{version_id}")


def ensure_active(
    kind: str, version_id: str, *, db: Optional[Session] = None, updated_by: str = "system"
) -> bool:
    with _session(db) as s:
        if s.execute(sa.select(_A.c.kind).where(_A.c.kind == kind)).first() is not None:
            return False
        try:
            s.execute(
                _A.insert().values(
                    kind=kind, version_id=version_id, updated_at=_now(), updated_by=updated_by
                )
            )
            s.commit()
            return True
        except IntegrityError:
            s.rollback()
            return False


def delete_version(kind: str, version_id: str, *, db: Optional[Session] = None) -> None:
    with _session(db) as s:
        if _lock_version(s, kind, version_id) is None:
            s.rollback()
            raise KeyError(f"version not found: {kind}/{version_id}")
        active = s.execute(sa.select(_A.c.version_id).where(_A.c.kind == kind)).first()
        if active is not None and active.version_id == version_id:
            s.rollback()
            raise PromptVersionActive(_ACTIVE_DELETE_ERR)
        try:
            s.execute(_V.delete().where(_V.c.kind == kind, _V.c.version_id == version_id))
            s.commit()
        except IntegrityError as exc:
            s.rollback()
            raise PromptVersionActive(_ACTIVE_DELETE_ERR) from exc


def insert_custom_kind(
    key: str,
    label: str,
    first_version: Dict[str, Any],
    *,
    db: Optional[Session] = None,
    updated_by: str = "admin",
) -> bool:
    now = _now()
    with _session(db) as s:
        try:
            s.execute(
                _K.insert().values(key=key, label=label, created_at=now, created_by=updated_by)
            )
            s.execute(
                _V.insert().values(
                    **_version_insert_values(
                        {**first_version, "kind": key}, now=now, updated_by=updated_by
                    )
                )
            )
            s.execute(
                _A.insert().values(
                    kind=key, version_id=first_version["id"], updated_at=now, updated_by=updated_by
                )
            )
            s.commit()
            return True
        except IntegrityError:
            s.rollback()
            return False


def delete_custom_kind(key: str, *, db: Optional[Session] = None) -> bool:
    with _session(db) as s:
        if s.execute(_K.delete().where(_K.c.key == key)).rowcount == 0:
            s.rollback()
            return False
        s.execute(_A.delete().where(_A.c.kind == key))
        s.execute(_V.delete().where(_V.c.kind == key))
        s.commit()
        return True


def export_pool(db: Optional[Session] = None) -> Dict[str, Any]:
    with _session(db) as s:
        return prompt_pool_upgrade.payload_from_rows(s.connection())


def replace_pool(
    payload: Mapping[str, Any], *, db: Optional[Session] = None, updated_by: str = "admin_import"
) -> int:
    with _session(db) as s:
        written = prompt_pool_upgrade.write_rows(
            s.connection(), payload, replace=True, updated_by=updated_by
        )
        # Rows written on the connection are invisible to the revision's table watch.
        capability_revision.mark_on_commit(s)
        s.commit()
        return written

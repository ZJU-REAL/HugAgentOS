"""Row storage for the prompt version pool.

Every version is its own row in ``prompt_pool_versions``; the version each kind runs is a row
in ``prompt_pool_active``; administrator-created kinds are rows in ``prompt_pool_kinds``.
A write touches only the rows it changes, so saving one version can no longer overwrite
another version, the active map or the kind list.

Each version row carries ``revision``. Callers that edit a whole version on behalf of a
person pass the revision they loaded (``expected_revision``); a mismatch raises
:class:`PromptVersionConflict` instead of silently replacing someone else's save. Internal
edits that change a few parts use :func:`mutate_parts`, which re-reads and retries so edits
to different parts merge.

Reads go to the database every time; there is no worker-local copy to go stale.
"""
from __future__ import annotations

import copy
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.db import prompt_pool_upgrade
from core.db.engine import SessionLocal
from core.db.models import PromptPoolActive, PromptPoolKind, PromptPoolVersion

_V = PromptPoolVersion.__table__
_A = PromptPoolActive.__table__
_K = PromptPoolKind.__table__

MUTATE_ATTEMPTS = 8


class PromptVersionConflict(Exception):
    """The version changed (or was deleted) after the caller loaded it."""

    def __init__(self, kind: str, version_id: str, current: Optional[Dict[str, Any]]):
        self.kind = kind
        self.version_id = version_id
        self.current = current
        super().__init__(f"prompt version changed since it was loaded: {kind}/{version_id}")


class PromptVersionExists(Exception):
    """A version with this kind and id already exists."""


class PromptVersionActive(ValueError):
    """The version is active and cannot be deleted."""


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


# ── Reads ────────────────────────────────────────────────────────────────────


def get_version(kind: str, version_id: str, db: Optional[Session] = None) -> Optional[Dict[str, Any]]:
    with _session(db) as s:
        row = s.execute(
            sa.select(_V).where(_V.c.kind == kind, _V.c.version_id == version_id)
        ).mappings().first()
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
        row = s.execute(
            sa.select(_V)
            .join(_A, sa.and_(_A.c.kind == _V.c.kind, _A.c.version_id == _V.c.version_id))
            .where(_A.c.kind == kind)
        ).mappings().first()
        return _row_to_version(row) if row is not None else None


def list_custom_kinds(db: Optional[Session] = None) -> List[Dict[str, str]]:
    with _session(db) as s:
        rows = s.execute(sa.select(_K.c.key, _K.c.label).order_by(_K.c.created_at, _K.c.key))
        return [{"key": r.key, "label": r.label} for r in rows]


def custom_kind_exists(key: str, db: Optional[Session] = None) -> bool:
    with _session(db) as s:
        return s.execute(sa.select(_K.c.key).where(_K.c.key == key)).first() is not None


# ── Writes ───────────────────────────────────────────────────────────────────


def insert_version(
    version: Dict[str, Any],
    *,
    db: Optional[Session] = None,
    updated_by: str = "system",
) -> Dict[str, Any]:
    """Create a version. Raises :class:`PromptVersionExists` if it already exists."""
    now = _now()
    values = {
        "kind": version["kind"],
        "version_id": version["id"],
        "name": version.get("name") or version["id"],
        "description": version.get("description") or "",
        "parts": clone(version.get("parts") or []),
        "revision": 1,
        "seeded_part_ids": version.get("seeded_part_ids"),
        "created_at": now,
        "updated_at": now,
        "updated_by": updated_by,
    }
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
    """Create a version unless it exists (startup seeding in several workers at once)."""
    try:
        insert_version(version, db=db, updated_by=updated_by)
    except PromptVersionExists:
        return False
    return True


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
    """Change one version in a single conditional UPDATE.

    With ``expected_revision`` the update only applies if nobody saved the version since it
    was loaded; otherwise :class:`PromptVersionConflict` carries the current version.
    Raises ``KeyError`` when the version does not exist and no revision was expected.
    """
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
        result = s.execute(_V.update().where(*where).values(**values))
        if result.rowcount != 1:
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
    """Apply ``mutate`` to the latest parts and save, retrying if another save landed first.

    ``mutate`` receives a copy of the current parts and returns the new list, or ``None`` to
    leave the version unchanged (then the current version is returned without a write).
    Returns ``None`` when the version does not exist. Two people editing different parts of
    one version both keep their edit.
    """
    with _session(db) as s:
        for _ in range(MUTATE_ATTEMPTS):
            # The row lock queues concurrent edits on PostgreSQL; SQLite ignores it and
            # relies on the revision check and retry below.
            row = s.execute(
                sa.select(_V)
                .where(_V.c.kind == kind, _V.c.version_id == version_id)
                .with_for_update()
            ).mappings().first()
            if row is None:
                s.commit()
                return None
            current = _row_to_version(row)
            new_parts = mutate(clone(current["parts"]))
            if new_parts is None:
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
    """Save an editor's copy of a version, merging with saves made since it was loaded.

    ``mine`` is ``{name, description, parts}`` as the editor saves it (None fields are left
    alone); ``base`` is the same version as the editor loaded it, at ``expected_revision``.
    Nothing is refused for being stale:

    - unchanged since loading, or no ``base``/``expected_revision`` (old clients): ``mine``
      is written as is;
    - changed since loading: ``base``/``mine``/stored are merged by part and by line
      (:mod:`core.llm.prompt_merge`); where both changed the same lines the later save
      (``mine``) wins and the stored copy is kept as a new version ``<id>-conflict-<time>``;
    - deleted since loading: ``mine`` is saved again under the same id.

    Returns ``{"version", "merged", "conflicts", "conflict_copy", "recreated", "merged_with"}``.
    Raises ``KeyError`` when the version does not exist and the caller did not load it.
    """
    from core.llm import prompt_merge

    with _session(db) as s:
        for _ in range(MUTATE_ATTEMPTS):
            report = _save_merged_once(
                s, prompt_merge, kind, version_id, mine, base, expected_revision, updated_by
            )
            if report is not None:
                return report
        raise PromptVersionConflict(kind, version_id, get_version(kind, version_id, db=s))


def _save_merged_once(
    s: Session,
    prompt_merge: Any,
    kind: str,
    version_id: str,
    mine: Dict[str, Any],
    base: Optional[Dict[str, Any]],
    expected_revision: Optional[int],
    updated_by: str,
) -> Optional[Dict[str, Any]]:
    """One locked attempt; None when another save slipped in (SQLite has no row locks)."""
    row = s.execute(
        sa.select(_V)
        .where(_V.c.kind == kind, _V.c.version_id == version_id)
        .with_for_update()
    ).mappings().first()
    now = _now()
    report: Dict[str, Any] = {
        "merged": False,
        "conflicts": [],
        "conflict_copy": None,
        "recreated": False,
        "merged_with": None,
    }
    if row is None:
        if expected_revision is None:
            s.rollback()
            raise KeyError(f"version not found: {kind}/{version_id}")
        try:
            s.execute(
                _V.insert().values(
                    kind=kind,
                    version_id=version_id,
                    name=mine.get("name") or version_id,
                    description=mine.get("description") or "",
                    parts=clone(mine.get("parts") or []),
                    revision=1,
                    created_at=now,
                    updated_at=now,
                    updated_by=updated_by,
                )
            )
            s.commit()
        except IntegrityError:
            s.rollback()  # someone recreated it first: merge with theirs on the next attempt
            return None
        report["recreated"] = True
        report["version"] = get_version(kind, version_id, db=s)
        return report

    current = _row_to_version(row)
    values: Dict[str, Any] = {}
    stale = (
        base is not None
        and expected_revision is not None
        and int(expected_revision) != current["revision"]
    )
    if stale:
        if mine.get("parts") is None:
            mine = {**mine, "parts": base.get("parts") or []}
        result = prompt_merge.merge_version(base, mine, current)
        values["parts"] = sorted(result.parts, key=lambda p: p.get("sort_order") or 0)
        if result.name is not None:
            values["name"] = result.name
        if result.description is not None:
            values["description"] = result.description
        report["merged"] = True
        report["merged_with"] = current["updated_by"]
        report["conflicts"] = result.conflicts
        if result.conflicts:
            copy_id = f"{version_id[:70]}-conflict-{now.strftime('%Y%m%d%H%M%S%f')}"
            who = current["updated_by"] or ""
            s.execute(
                _V.insert().values(
                    kind=kind,
                    version_id=copy_id,
                    name=f"{current['name']}（冲突副本 {who}）".strip()[:255],
                    description=current["description"],
                    parts=clone(current["parts"]),
                    revision=1,
                    created_at=now,
                    updated_at=now,
                    updated_by=current["updated_by"],
                )
            )
            report["conflict_copy"] = copy_id
    else:
        for key in ("name", "description", "parts"):
            if mine.get(key) is not None:
                values[key] = clone(mine[key])
    written = s.execute(
        _V.update()
        .where(
            _V.c.kind == kind,
            _V.c.version_id == version_id,
            _V.c.revision == current["revision"],
        )
        .values(revision=_V.c.revision + 1, updated_at=now, updated_by=updated_by, **values)
    )
    if written.rowcount != 1:
        s.rollback()
        return None
    s.commit()
    report["version"] = get_version(kind, version_id, db=s)
    return report


def backfill_parts(
    kind: str,
    version_id: str,
    fs_parts: List[Dict[str, Any]],
    *,
    db: Optional[Session] = None,
    updated_by: str = "system_seed",
) -> List[str]:
    """Add built-in parts this version has never been offered; returns the added part ids.

    Parts an administrator removed after they were offered are not added again. A version
    converted from the old storage has no record yet, so its first backfill adds every
    missing built-in part, as the old seeding did on every start.
    """
    fs_ids = [p["part_id"] for p in fs_parts]
    with _session(db) as s:
        for _ in range(MUTATE_ATTEMPTS):
            row = s.execute(
                sa.select(_V)
                .where(_V.c.kind == kind, _V.c.version_id == version_id)
                .with_for_update()
            ).mappings().first()
            if row is None:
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
            written = s.execute(
                _V.update()
                .where(
                    _V.c.kind == kind,
                    _V.c.version_id == version_id,
                    _V.c.revision == row["revision"],
                )
                .values(**values)
            )
            if written.rowcount == 1:
                s.commit()
                return [p["part_id"] for p in missing]
            s.rollback()
        return []


def set_active(
    kind: str, version_id: str, *, db: Optional[Session] = None, updated_by: str = "admin"
) -> None:
    """Point ``kind`` at ``version_id``. Raises ``KeyError`` if the version does not exist."""
    with _session(db) as s:
        for _ in range(MUTATE_ATTEMPTS):
            exists = s.execute(
                sa.select(_V.c.version_id)
                .where(_V.c.kind == kind, _V.c.version_id == version_id)
                .with_for_update()
            ).first()
            if exists is None:
                s.rollback()
                raise KeyError(f"version not found: {kind}/{version_id}")
            values = {"version_id": version_id, "updated_at": _now(), "updated_by": updated_by}
            try:
                if s.execute(_A.update().where(_A.c.kind == kind).values(**values)).rowcount == 0:
                    s.execute(_A.insert().values(kind=kind, **values))
                s.commit()
                return
            except IntegrityError:
                # Another worker inserted this kind's row first, or the version was deleted
                # in between (the foreign key refuses it). Look again.
                s.rollback()
        raise RuntimeError(f"could not activate {kind}/{version_id}")


def ensure_active(
    kind: str, version_id: str, *, db: Optional[Session] = None, updated_by: str = "system"
) -> bool:
    """Activate ``version_id`` only if ``kind`` has no active version yet."""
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
        except IntegrityError:
            s.rollback()
            return False
        return True


def delete_version(kind: str, version_id: str, *, db: Optional[Session] = None) -> None:
    """Delete one version. Raises :class:`PromptVersionActive` or ``KeyError``.

    Locks the version row before reading the activation, the same order as
    :func:`set_active`, so a concurrent activate and delete queue instead of deadlocking.
    """
    with _session(db) as s:
        exists = s.execute(
            sa.select(_V.c.version_id)
            .where(_V.c.kind == kind, _V.c.version_id == version_id)
            .with_for_update()
        ).first()
        if exists is None:
            s.rollback()
            raise KeyError(f"version not found: {kind}/{version_id}")
        active = s.execute(sa.select(_A.c.version_id).where(_A.c.kind == kind)).first()
        if active is not None and active.version_id == version_id:
            s.rollback()
            raise PromptVersionActive(
                "cannot delete the currently active version; activate another first"
            )
        try:
            s.execute(_V.delete().where(_V.c.kind == kind, _V.c.version_id == version_id))
            s.commit()
        except IntegrityError as exc:
            # Activated after the check above (only possible where row locks are no-ops).
            s.rollback()
            raise PromptVersionActive(
                "cannot delete the currently active version; activate another first"
            ) from exc


def insert_custom_kind(
    key: str,
    label: str,
    first_version: Dict[str, Any],
    *,
    db: Optional[Session] = None,
    updated_by: str = "admin",
) -> bool:
    """Create a kind with its first version, active, in one transaction. False if it exists."""
    now = _now()
    with _session(db) as s:
        try:
            s.execute(_K.insert().values(key=key, label=label, created_at=now, created_by=updated_by))
            s.execute(
                _V.insert().values(
                    kind=key,
                    version_id=first_version["id"],
                    name=first_version.get("name") or first_version["id"],
                    description=first_version.get("description") or "",
                    parts=clone(first_version.get("parts") or []),
                    revision=1,
                    created_at=now,
                    updated_at=now,
                    updated_by=updated_by,
                )
            )
            s.execute(
                _A.insert().values(
                    kind=key, version_id=first_version["id"], updated_at=now, updated_by=updated_by
                )
            )
            s.commit()
        except IntegrityError:
            s.rollback()
            return False
        return True


def delete_custom_kind(key: str, *, db: Optional[Session] = None) -> bool:
    """Delete a custom kind with all of its versions. False if it does not exist."""
    with _session(db) as s:
        if s.execute(_K.delete().where(_K.c.key == key)).rowcount == 0:
            s.rollback()
            return False
        s.execute(_A.delete().where(_A.c.kind == key))
        s.execute(_V.delete().where(_V.c.kind == key))
        s.commit()
        return True


# ── Whole-pool snapshot (explicit administrator import/export only) ──────────


def export_pool(db: Optional[Session] = None) -> Dict[str, Any]:
    """The pool in the legacy document shape ``{active, versions, custom_kinds}``."""
    with _session(db) as s:
        return prompt_pool_upgrade.payload_from_rows(s.connection())


def replace_pool(
    payload: Mapping[str, Any], *, db: Optional[Session] = None, updated_by: str = "admin_import"
) -> int:
    """Replace the whole pool from a legacy document in one transaction (snapshot import)."""
    with _session(db) as s:
        written = prompt_pool_upgrade.write_rows(
            s.connection(), payload, replace=True, updated_by=updated_by
        )
        s.commit()
        return written


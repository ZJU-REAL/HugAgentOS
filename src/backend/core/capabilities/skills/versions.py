"""Skill version history: snapshot, list, read and roll back admin_skills content."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
import weakref
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterator, Literal, Optional

import sqlalchemy as sa
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from core.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.infra.time import utc_now

VersionSource = Literal["manual", "correction", "evolution", "distillation", "import", "rollback"]
Bump = Literal["patch", "minor"]

logger = logging.getLogger(__name__)

SOURCES = frozenset({"manual", "correction", "evolution", "distillation", "import", "rollback"})
_HINT_KEY = "skill_version_hint"
_CONTENT_FIELDS = ("skill_content", "extra_files")
_READY_ENGINES: "weakref.WeakSet" = weakref.WeakSet()
_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---", re.S)
_VERSION_LINE = re.compile(r"(?m)^version:[ \t]*.*$")


@dataclass(frozen=True)
class SkillVersionRow:
    skill_id: str
    version: str
    skill_content: str
    extra_files: dict
    source: str
    source_ref: Optional[str]
    parent_version: Optional[str]
    created_by: Optional[str]
    created_at: Optional[datetime]
    seq: int = 0
    file_names: list[str] = field(default_factory=list)
    files_hash: str = ""


@contextmanager
def version_context(
    db: Session,
    *,
    source: VersionSource,
    actor: Optional[str] = None,
    source_ref: Optional[str] = None,
    bump: Bump = "patch",
) -> Iterator[None]:
    if source not in SOURCES:
        raise ValueError(f"unknown skill version source: {source}")
    previous = db.info.get(_HINT_KEY)
    db.info[_HINT_KEY] = {"source": source, "actor": actor, "source_ref": source_ref, "bump": bump}
    try:
        yield
    finally:
        if previous is None:
            db.info.pop(_HINT_KEY, None)
        else:
            db.info[_HINT_KEY] = previous


def create_version(
    db: Session,
    skill_id: str,
    *,
    skill_content: str,
    extra_files: dict,
    source: VersionSource,
    source_ref: Optional[str],
    actor: str,
    bump: Bump = "patch",
) -> SkillVersionRow:
    from core.db.models import AdminSkill

    row = db.query(AdminSkill).filter(AdminSkill.skill_id == skill_id).first()
    if row is None:
        raise ResourceNotFoundError("skill", skill_id)
    if not isinstance(skill_content, str) or not skill_content.strip():
        raise BadRequestError("技能内容不能为空")
    with version_context(db, source=source, actor=actor, source_ref=source_ref, bump=bump):
        previous_content = row.skill_content or ""
        row.skill_content = skill_content
        row.extra_files = dict(extra_files or {})
        _sync_denormalized(row, previous_content)
        row.updated_at = utc_now()
        db.flush()
    return get_version(db, skill_id, row.version)


def list_versions(db: Session, skill_id: str, *, include_files: bool = False) -> list[SkillVersionRow]:
    from core.db.models import AdminSkillVersion

    rows = (
        db.query(AdminSkillVersion)
        .filter(AdminSkillVersion.skill_id == skill_id)
        .order_by(AdminSkillVersion.seq.desc())
        .all()
    )
    holders = {r.version: r for r in rows if r.extra_files is not None}
    out = []
    for r in rows:
        files = r.extra_files if r.extra_files is not None else (
            holders[r.files_version].extra_files if r.files_version in holders else None
        )
        if files is None and r.files_version:
            files = _files_of(db, skill_id, r.files_version)
        out.append(_to_row(r, files or {}, include_files=include_files))
    return out


def get_version(db: Session, skill_id: str, version: str) -> SkillVersionRow:
    from core.db.models import AdminSkillVersion

    r = (
        db.query(AdminSkillVersion)
        .filter(AdminSkillVersion.skill_id == skill_id, AdminSkillVersion.version == version)
        .first()
    )
    if r is None:
        raise ResourceNotFoundError("skill version", f"{skill_id}@{version}")
    files = r.extra_files if r.extra_files is not None else _files_of(db, skill_id, r.files_version)
    return _to_row(r, files or {}, include_files=True)


def rollback(
    db: Session, skill_id: str, to_version: str, *, actor: str, source_ref: Optional[str],
) -> SkillVersionRow:
    target = get_version(db, skill_id, to_version)
    return create_version(
        db, skill_id, skill_content=target.skill_content, extra_files=target.extra_files,
        source="rollback", source_ref=source_ref or f"rollback:{to_version}", actor=actor,
    )


def current_snapshot(db: Session, skill_id: str) -> dict[str, Any]:
    from core.db.models import AdminSkill

    row = db.query(AdminSkill).filter(AdminSkill.skill_id == skill_id).first()
    if row is None:
        raise ResourceNotFoundError("skill", skill_id)
    return {"version": row.version or "1.0.0", "skill_content": row.skill_content or "", "extra_files": dict(row.extra_files or {})}


def snapshot_pending_changes(session: Session) -> None:
    """before_flush listener: record a version row for each created/changed AdminSkill."""
    from core.db.models import AdminSkill, AdminSkillVersion

    deleted = [o for o in session.deleted if isinstance(o, AdminSkill)]
    created = [o for o in session.new if isinstance(o, AdminSkill)]
    changed = [o for o in session.dirty if isinstance(o, AdminSkill) and o not in session.deleted and _content_changed(o)]
    if not (deleted or created or changed):
        return
    conn = session.connection()
    if not _history_available(conn):
        return
    versions = AdminSkillVersion.__table__
    for obj in deleted:
        conn.execute(sa.delete(versions).where(versions.c.skill_id == obj.skill_id))
    hint = dict(session.info.get(_HINT_KEY) or {})
    for obj in created:
        if obj.skill_id:
            _record(session, conn, obj, hint, persisted=None)
    for obj in changed:
        _record(session, conn, obj, hint, persisted=_persisted_state(conn, obj.skill_id))


def _history_available(conn) -> bool:
    if conn.engine in _READY_ENGINES:
        return True
    if sa.inspect(conn).has_table("admin_skill_versions"):
        _READY_ENGINES.add(conn.engine)
        return True
    logger.warning("admin_skill_versions is missing; skill change not versioned")
    return False


def _content_changed(obj) -> bool:
    state = sa_inspect(obj)
    return any(state.attrs[name].history.has_changes() for name in _CONTENT_FIELDS)


def _persisted_state(conn, skill_id: str) -> Optional[dict]:
    from core.db.models import AdminSkill

    table = AdminSkill.__table__
    query = sa.select(table.c.version, table.c.skill_content, table.c.extra_files).where(table.c.skill_id == skill_id)
    if conn.dialect.name == "postgresql":
        query = query.with_for_update()
    row = conn.execute(query).first()
    if row is None:
        return None
    return {"version": row.version or "1.0.0", "skill_content": row.skill_content or "", "extra_files": dict(row.extra_files or {})}


def _history(conn, skill_id: str) -> list[dict]:
    from core.db.models import AdminSkillVersion

    t = AdminSkillVersion.__table__
    rows = conn.execute(
        sa.select(t.c.seq, t.c.version, t.c.content_hash, t.c.files_hash, t.c.files_version)
        .where(t.c.skill_id == skill_id).order_by(t.c.seq)
    ).all()
    return [dict(r._mapping) for r in rows]


def _record(session, conn, obj, hint: dict, *, persisted: Optional[dict]) -> None:
    from core.db.models import AdminSkillVersion

    history = _history(conn, obj.skill_id)
    labels = {h["version"] for h in history}

    def add(*, version, content, files, source, source_ref, actor, parent):
        files_hash = _files_hash(files)
        holder = _files_holder(history, files_hash)
        row = AdminSkillVersion(
            id=uuid.uuid4().hex, skill_id=obj.skill_id, seq=(history[-1]["seq"] + 1) if history else 1,
            version=version, skill_content=content, extra_files=None if holder else dict(files),
            files_version=holder, files_hash=files_hash, content_hash=_content_hash(content),
            source=source, source_ref=source_ref, parent_version=parent,
            created_by=actor, created_at=utc_now(),
        )
        session.add(row)
        history.append({"seq": row.seq, "version": version, "content_hash": row.content_hash, "files_hash": files_hash, "files_version": holder})
        labels.add(version)

    parent = None
    if persisted is not None:
        old_hash, old_files = _content_hash(persisted["skill_content"]), _files_hash(persisted["extra_files"])
        current = next((h for h in history if h["version"] == persisted["version"]), None)
        if current is None or current["content_hash"] != old_hash or current["files_hash"] != old_files:
            add(
                version=_free_label(persisted["version"], labels, history, "patch"),
                content=persisted["skill_content"], files=persisted["extra_files"],
                source="manual", source_ref="baseline", actor=None,
                parent=history[-1]["version"] if history else None,
            )
        parent = history[-1]["version"]

    files = dict(obj.extra_files or {})
    requested = str(obj.version or "").strip() or "1.0.0"
    if persisted is not None and requested in labels:
        last = history[-1]
        unchanged = _with_frontmatter_version(obj.skill_content or "", last["version"])
        if _content_hash(unchanged) == last["content_hash"] and _files_hash(files) == last["files_hash"]:
            obj.version = last["version"]
            if unchanged != (obj.skill_content or ""):
                obj.skill_content = unchanged
            return
    label = _free_label(requested, labels, history, hint.get("bump") or "patch")
    content = _with_frontmatter_version(obj.skill_content or "", label)
    obj.version = label
    if content != (obj.skill_content or ""):
        obj.skill_content = content
    add(
        version=label, content=content, files=files,
        source=hint.get("source") or ("import" if persisted is None else "manual"),
        source_ref=hint.get("source_ref"), actor=hint.get("actor"), parent=parent,
    )


def _free_label(requested: str, labels: set, history: list[dict], bump: str) -> str:
    if requested and requested not in labels:
        return requested
    label = _bump(history[-1]["version"] if history else (requested or "1.0.0"), bump)
    while label in labels:
        label = _bump(label, "patch")
    return label


def _bump(version: str, kind: str) -> str:
    parts = str(version or "1.0.0").split(".")
    nums = [int(m.group(0)) if (m := re.match(r"\d+", p)) else 0 for p in parts[:3]]
    nums.extend([0] * (3 - len(nums)))
    if kind == "minor":
        nums[1], nums[2] = nums[1] + 1, 0
    else:
        nums[2] += 1
    return ".".join(str(n) for n in nums)


def _with_frontmatter_version(content: str, version: str) -> str:
    match = _FRONTMATTER.match(content)
    if not match:
        return content
    block = match.group(1)
    updated, count = _VERSION_LINE.subn(f"version: {version}", block, count=1)
    return content if not count or updated == block else content[: match.start(1)] + updated + content[match.end(1):]


def _sync_denormalized(row, previous_content: str) -> None:
    from core.capabilities.skills.registry import load_skill_metadata_from_str

    try:
        old = load_skill_metadata_from_str(previous_content, row.skill_id)
        new = load_skill_metadata_from_str(row.skill_content, row.skill_id)
    except Exception:  # noqa: BLE001
        return
    if new.name and row.display_name == old.name:
        row.display_name = new.name
    if new.description and row.description == old.description:
        row.description = new.description


def _content_hash(content: str) -> str:
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()


def _files_hash(files: dict) -> str:
    return hashlib.sha256(json.dumps(files or {}, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def _files_holder(history: list[dict], files_hash: str) -> Optional[str]:
    return next((h["files_version"] or h["version"] for h in reversed(history) if h["files_hash"] == files_hash), None)


def _files_of(db: Session, skill_id: str, version: Optional[str]) -> dict:
    from core.db.models import AdminSkillVersion

    if not version:
        return {}
    files = db.query(AdminSkillVersion.extra_files).filter(
        AdminSkillVersion.skill_id == skill_id, AdminSkillVersion.version == version,
    ).scalar()
    return dict(files or {})


def _to_row(r, files: dict, *, include_files: bool) -> SkillVersionRow:
    return SkillVersionRow(
        skill_id=r.skill_id, version=r.version, skill_content=r.skill_content,
        extra_files=dict(files) if include_files else {},
        source=r.source, source_ref=r.source_ref, parent_version=r.parent_version,
        created_by=r.created_by, created_at=r.created_at, seq=r.seq,
        file_names=sorted(files), files_hash=r.files_hash,
    )

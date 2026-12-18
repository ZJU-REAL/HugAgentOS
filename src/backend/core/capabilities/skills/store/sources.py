"""What object storage should hold for a skill: its database row or its built-in folder.

A skill id is published at most twice: once in the shared scope (a shared
database row, or else the built-in folder of that id) and once in its owner's
scope when the database row is private. Only dependency-ready rows publish.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from core.capabilities.skills.store import files as skill_files
from core.capabilities.constants import SKILL_MD_NAME


@dataclass(frozen=True)
class Source:
    skill_id: str
    owner: Optional[str]
    fingerprint: str
    # Returns the files with the fingerprint and owner of the state actually read.
    load: Callable[[], tuple[dict[str, bytes], str, Optional[str]]]

    @property
    def builtin(self) -> bool:
        """A shipped folder: read straight from disk, never from object storage."""
        return self.fingerprint.startswith("fs:")


def builtin_root() -> Path:
    from extensions.paths import SKILLS_DIR

    return (SKILLS_DIR / "default").resolve()


_BUILTIN_IDS: dict[Path, frozenset] = {}


def builtin_ids() -> set[str]:
    """Shipped skill ids, listed once per process (they change only with a deployment)."""
    root = builtin_root()
    if root not in _BUILTIN_IDS:
        _BUILTIN_IDS[root] = frozenset(
            p.parent.name for p in root.glob(f"*/{SKILL_MD_NAME}") if p.is_file()
        ) if root.is_dir() else frozenset()
    return set(_BUILTIN_IDS[root])


_BUILTIN_CACHE: dict[str, str] = {}


def _builtin(skill_id: str) -> Optional[Source]:
    folder = builtin_root() / skill_id
    if not (folder / SKILL_MD_NAME).is_file():
        return None
    # A shipped folder changes only with a deployment, which restarts the process:
    # hash it once per process.
    fingerprint = _BUILTIN_CACHE.get(skill_id)
    if fingerprint is None:
        fingerprint = "fs:" + skill_files.tree_digest(skill_files.read_tree(folder))
        _BUILTIN_CACHE[skill_id] = fingerprint

    def load():
        files = skill_files.read_tree(folder)
        return files, "fs:" + skill_files.tree_digest(files), None

    return Source(skill_id, None, fingerprint, load)


def _db_fingerprint(updated_at, version) -> str:
    stamp = updated_at.isoformat() if hasattr(updated_at, "isoformat") else str(updated_at or "")
    return f"db:{stamp}:{version or ''}"


def _db_load(skill_id: str):
    from core.db.engine import SessionLocal
    from core.db.models import AdminSkill

    with SessionLocal() as db:
        row = (
            db.query(AdminSkill.skill_content, AdminSkill.extra_files, AdminSkill.owner_user_id,
                     AdminSkill.updated_at, AdminSkill.version)
            .filter(AdminSkill.skill_id == skill_id, AdminSkill.dep_status == "ready")
            .first()
        )
    if row is None:
        raise FileNotFoundError(skill_id)
    files = skill_files.decode_files(str(row.skill_content or ""), dict(row.extra_files or {}))
    return files, _db_fingerprint(row.updated_at, row.version), row.owner_user_id or None


def _db_rows(skill_ids: Optional[Iterable[str]]):
    from core.db.engine import SessionLocal
    from core.db.models import AdminSkill

    with SessionLocal() as db:
        query = db.query(
            AdminSkill.skill_id, AdminSkill.owner_user_id, AdminSkill.updated_at, AdminSkill.version
        ).filter(AdminSkill.dep_status == "ready")
        if skill_ids is not None:
            ids = list(skill_ids)
            if not ids:
                return []
            query = query.filter(AdminSkill.skill_id.in_(ids))
        return query.all()


def desired(skill_ids: Optional[Iterable[str]] = None) -> dict[str, list[Source]]:
    """Sources by skill id; ``None`` means every skill."""
    ids = None if skill_ids is None else set(skill_ids)
    wanted: dict[str, list[Source]] = {}
    shared_db: set[str] = set()
    for row in _db_rows(ids):
        sid = row.skill_id
        owner = row.owner_user_id or None
        wanted.setdefault(sid, []).append(Source(
            sid, owner, _db_fingerprint(row.updated_at, row.version),
            lambda sid=sid: _db_load(sid)))
        if owner is None:
            shared_db.add(sid)
    for sid in (builtin_ids() if ids is None else ids & builtin_ids()) - shared_db:
        source = _builtin(sid)
        if source is not None:
            wanted.setdefault(sid, []).append(source)
    return wanted


def visible_links(user_id: Optional[str]) -> dict[str, Optional[str]]:
    """``{skill id: owner}`` a user's sandbox lists under /workspace/skills.

    Shared skills plus the user's own private ones (which win over a shared
    skill of the same id), from ``desired_cached``: a command pays no query
    unless a skill was written since.
    """
    links: dict[str, Optional[str]] = {}
    for sid, items in desired_cached(None).items():
        owners = {source.owner for source in items}
        if user_id and user_id in owners:
            links[sid] = user_id
        elif None in owners:
            links[sid] = None
    return links


_DESIRED: dict = {"revision": object(), "entries": {}}


def desired_cached(skill_ids: Optional[Iterable[str]] = None) -> dict[str, list[Source]]:
    """``desired`` for readers, reused until the capability revision moves.

    Every committed skill write moves the revision, so a reader is never served
    a state older than the last commit it could observe (publishers always call
    ``desired`` itself, under the skill's lock).
    """
    from core.db.capability_revision import current_revision

    revision = current_revision()
    if revision is None:
        return desired(skill_ids)
    if _DESIRED["revision"] != revision:
        _DESIRED["revision"], _DESIRED["entries"] = revision, {}
    entries = _DESIRED["entries"]
    key = None if skill_ids is None else tuple(sorted(set(skill_ids)))
    if key not in entries:
        if len(entries) > 4096:
            entries.clear()
        entries[key] = desired(skill_ids)
    return entries[key]

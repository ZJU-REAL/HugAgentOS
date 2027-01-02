"""Create a bounded manifest in one transaction; edition models are supplied by callers."""

import uuid
from dataclasses import dataclass
from typing import Any

from core.foundation.db.repository import AuditLogRepository
from core.foundation.db.write_locks import lock_folder_owner
from core.workspace.files import storage as object_storage
from core.workspace.files.edition import owner_space
from core.workspace.files.spaces.files import SpaceFiles
from core.workspace.files.spaces.leases import space_lock
from sqlalchemy import or_
from sqlalchemy.orm import Session

_MAX_FOLDERS = 1600


@dataclass(frozen=True)
class _OwnedFolders:
    """The live folder rows of one owner: a user's, or a team's."""

    db: Session
    model: Any
    owner_column: str
    owner_id: str

    def query(self):
        return self.db.query(self.model).filter(
            getattr(self.model, self.owner_column) == self.owner_id,
            self.model.deleted_at.is_(None),
        )

    def path(self, folder_id, *, lock: bool) -> str:
        """The folder's path, checked up to the root."""
        names, seen = [], set()
        while folder_id:
            if folder_id in seen:
                raise ValueError("文件夹层级非法")
            seen.add(folder_id)
            query = self.query().filter(self.model.folder_id == folder_id).populate_existing()
            folder = (query.with_for_update() if lock else query).first()
            if folder is None:
                raise ValueError("目标文件夹不存在")
            names.append(folder.name)
            folder_id = folder.parent_folder_id
        return "/".join(reversed(names))

    def add(self, paths: set[str], parent_folder_id, actor: str) -> dict:
        """Rows for the paths that have none yet; ``{path: folder_id}`` for all of them."""
        model, mapping = self.model, {"": parent_folder_id}
        for level in sorted({path.count("/") for path in paths}):
            level_paths = sorted(path for path in paths if path.count("/") == level)
            # One sibling lookup per level, not a query/commit per directory.
            parents = {mapping[path.rpartition("/")[0]] for path in level_paths}
            conditions = [model.parent_folder_id.in_([p for p in parents if p is not None])]
            if None in parents:
                conditions.append(model.parent_folder_id.is_(None))
            siblings = {
                (folder.parent_folder_id, folder.name): folder.folder_id
                for folder in self.query().filter(or_(*conditions)).all()
            }
            for path in level_paths:
                parent_path, _, name = path.rpartition("/")
                key = (mapping[parent_path], name)
                if key not in siblings:
                    siblings[key] = self._insert(*key, actor)
                mapping[path] = siblings[key]
            self.db.flush()
        return mapping

    def _insert(self, parent_folder_id, name: str, actor: str) -> str:
        folder_id = "fld_" + uuid.uuid4().hex
        values = {self.owner_column: self.owner_id}
        if hasattr(self.model, "created_by"):
            values["created_by"] = actor
        self.db.add(
            self.model(folder_id=folder_id, parent_folder_id=parent_folder_id, name=name, **values)
        )
        return folder_id


def _expand(paths) -> set[str]:
    """The paths with every directory above them."""
    expanded = set()
    for path in paths:
        parts = path.split("/")
        if any(
            not p or p != p.strip() or p in (".", "..") or "\\" in p or "\x00" in p or len(p) > 255
            for p in parts
        ):
            raise ValueError("文件夹路径非法")
        expanded.update("/".join(parts[:i]) for i in range(1, len(parts) + 1))
    if len(expanded) > _MAX_FOLDERS:
        raise ValueError("文件夹数量超出批次上限")
    return expanded


def create_folder_batch(
    db, *, model, owner_model, owner_column, owner_id, actor, paths, parent_folder_id=None
):
    expanded = _expand(paths)
    if owner_column == "user_id":
        if owner_id != actor:
            raise ValueError("Directory owner does not match the account")
        space = "personal"
    else:
        space = owner_space(owner_column, owner_id)
    folders = _OwnedFolders(db, model, owner_column, owner_id)
    # The directories come first, one storage request each: the owner's row, which uploads and
    # settings also wait for, is locked only for the rows. A directory left by a failure below is
    # empty and is reused by the next attempt.
    with space_lock(actor, engine=db.get_bind()):
        db.expire_all()
        try:
            base = folders.path(parent_folder_id, lock=False)
            SpaceFiles(db, actor, object_storage.get_storage()).ensure_directories_locked(
                space, ["/".join(filter(None, [base, path])) for path in expanded]
            )
            lock_folder_owner(db, owner_model, owner_column, owner_id)
            if folders.path(parent_folder_id, lock=True) != base:
                # Another member moved the shared folder meanwhile.
                raise ValueError("目标文件夹已变更，请刷新后重试")
            mapping = folders.add(expanded, parent_folder_id, actor)
            db.commit()
        except Exception:
            db.rollback()
            raise
    AuditLogRepository(db).create(
        dict(
            user_id=actor,
            action="folder.batch_create",
            resource_type="folder",
            resource_id=owner_id,
            details={"count": len(paths)},
            status="success",
        )
    )
    return {path: mapping[path] for path in paths}

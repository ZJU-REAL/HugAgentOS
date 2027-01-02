"""The folders of a user's own space, and saving chat files into them.

A change to the tree holds the account's space lock from reading the folder to the commit, so
two changes of one account never interleave. The account's row lock, which new artifacts and
settings also wait for, is taken only for the database part, after the storage work.
"""

from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from core.foundation.db.models import Artifact, UserFolder, UserShadow
from core.foundation.db.personal.file_indexes import conflict
from core.foundation.db.personal.file_names import check_name, is_personal_artifact
from core.foundation.db.repository import AuditLogRepository
from core.foundation.db.write_locks import lock_folder_owner
from core.foundation.infra.time import utc_now
from core.workspace.files.spaces.access import namespace
from core.workspace.files.spaces.files import SpaceFiles
from core.workspace.files.spaces.leases import space_lock
from core.workspace.files.spaces.tree import count_files
from core.workspace.files.storage import get_storage
from core.workspace.files.storage.entries import validate_key
from fastapi import HTTPException
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def clean_folder_name(name: str) -> Tuple[bool, str]:
    """``(True, cleaned name)``, or ``(False, reason)``; personal and team folders share the rule."""
    cleaned = (name or "").strip()
    if not cleaned:
        return False, "文件夹名称不能为空"
    if len(cleaned) > 255:
        return False, "文件夹名称过长"
    if (
        "/" in cleaned
        or "\\" in cleaned
        or any(ord(c) < 32 for c in cleaned)
        or cleaned in (".", "..")
    ):
        return False, "文件夹名称非法（不能包含 / 或仅为 . / ..）"
    return True, cleaned


@dataclass
class FolderResult:
    ok: bool
    message: str
    folder_id: Optional[str] = None
    artifact_id: Optional[str] = None


class UserFolderService:
    def __init__(self, db: Session):
        self.db = db
        self.audit = AuditLogRepository(db)

    def get(self, folder_id: str, *, lock: bool = False) -> Optional[UserFolder]:
        q = self.db.query(UserFolder).filter(
            UserFolder.folder_id == folder_id, UserFolder.deleted_at.is_(None)
        )
        return q.populate_existing().with_for_update().first() if lock else q.first()

    def get_owned(self, folder_id: str, user_id: str) -> Optional[UserFolder]:
        folder = self.get(folder_id)
        return folder if folder is not None and folder.user_id == user_id else None

    @contextmanager
    def _changing(self, actor: str):
        with space_lock(actor, engine=self.db.get_bind()):
            self.db.expire_all()
            yield

    def _lock_rows(self, user_id: str, *folder_ids: Optional[str]) -> List[UserFolder]:
        """The live folders, write-locked behind their owner's row."""
        lock_folder_owner(self.db, UserShadow, "user_id", user_id)
        rows = [self.get(folder_id, lock=True) for folder_id in folder_ids if folder_id is not None]
        if None in rows:
            raise HTTPException(409, "文件夹已被修改，请刷新后重试")
        return rows

    def _files(self, actor: str) -> SpaceFiles:
        return SpaceFiles(self.db, actor, get_storage())

    def list_by_user(self, user_id: str) -> List[UserFolder]:
        return (
            self.db.query(UserFolder)
            .filter(UserFolder.user_id == user_id, UserFolder.deleted_at.is_(None))
            .order_by(UserFolder.parent_folder_id.nullsfirst(), UserFolder.name)
            .all()
        )

    def get_tree(self, user_id: str) -> List[Dict[str, Any]]:
        all_folders = self.list_by_user(user_id)
        nodes = {
            f.folder_id: {
                "folder_id": f.folder_id,
                "user_id": f.user_id,
                "parent_folder_id": f.parent_folder_id,
                "name": f.name,
                "created_at": f.created_at.isoformat() if f.created_at else None,
                "children": [],
            }
            for f in all_folders
        }
        roots = []
        for f in all_folders:
            if f.parent_folder_id is None:
                roots.append(nodes[f.folder_id])
            elif f.parent_folder_id in nodes:
                nodes[f.parent_folder_id]["children"].append(nodes[f.folder_id])
        return roots

    def get_breadcrumb(self, folder_id: str, user_id: str) -> List[Dict[str, Any]]:
        chain, cur_id, seen = [], folder_id, set()
        while cur_id and cur_id not in seen:
            seen.add(cur_id)
            folder = self.get(cur_id)
            if folder is None or folder.user_id != user_id:
                break
            chain.append(folder)
            cur_id = folder.parent_folder_id
        return [
            {"folder_id": f.folder_id, "name": f.name, "parent_folder_id": f.parent_folder_id}
            for f in reversed(chain)
        ]

    def _has_sibling(
        self, user_id: str, parent_id: Optional[str], name: str, *, exclude_id: Optional[str] = None
    ) -> bool:
        parent_cond = (
            UserFolder.parent_folder_id.is_(None)
            if parent_id is None
            else UserFolder.parent_folder_id == parent_id
        )
        q = self.db.query(UserFolder).filter(
            UserFolder.user_id == user_id,
            parent_cond,
            UserFolder.name == name,
            UserFolder.deleted_at.is_(None),
        )
        if exclude_id is not None:
            q = q.filter(UserFolder.folder_id != exclude_id)
        return q.first() is not None

    def _audit_folder(
        self, actor: str, action: str, folder_id: str, details: Dict[str, Any]
    ) -> None:
        self.audit.create(
            {
                "user_id": actor,
                "action": action,
                "resource_type": "user_folder",
                "resource_id": folder_id,
                "details": details,
                "status": "success",
            }
        )

    def _folder_rel(self, folder: UserFolder) -> str:
        names, cur, seen = [folder.name], folder.parent_folder_id, set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            if (row := self.get(cur)) is None:
                break
            names.append(row.name)
            cur = row.parent_folder_id
        return "/".join(reversed(names))

    def create_folder(
        self, user_id: str, parent_folder_id: Optional[str], name: str, actor: str
    ) -> FolderResult:
        ok, cleaned = clean_folder_name(name)
        if not ok:
            return FolderResult(False, cleaned)
        with self._changing(actor):
            return self._create_folder(user_id, parent_folder_id, cleaned, actor)

    def _create_folder(
        self, user_id: str, parent_folder_id: Optional[str], cleaned: str, actor: str
    ) -> FolderResult:
        if parent_folder_id is not None:
            parent = self.get(parent_folder_id)
            if parent is None or parent.user_id != user_id:
                return FolderResult(False, "父文件夹不存在或不属于该用户")
        if self._has_sibling(user_id, parent_folder_id, cleaned):
            return FolderResult(False, "同级已有同名文件夹")
        if actor != user_id:
            return FolderResult(False, "无权创建该用户的文件夹")

        folder_id = f"ufld_{uuid.uuid4().hex[:16]}"
        folder = UserFolder(
            folder_id=folder_id, user_id=user_id, parent_folder_id=parent_folder_id, name=cleaned
        )

        path = self._folder_rel(folder)
        files = self._files(actor)
        info = files.storage.stat_object(files.grant("personal").key(path))
        if info is None:
            files.mkdir_locked("personal", path)
        elif not info.is_directory:
            raise conflict()
        self._lock_rows(user_id, parent_folder_id)
        self.db.add(folder)
        self.db.commit()
        self._audit_folder(
            actor,
            "user_folder.create",
            folder_id,
            {"user_id": user_id, "parent": parent_folder_id, "name": cleaned},
        )
        return FolderResult(True, "文件夹已创建", folder_id=folder_id)

    def rename_folder(self, folder_id: str, name: str, actor: str) -> FolderResult:
        with self._changing(actor):
            return self._rename_folder(folder_id, name, actor)

    def _rename_folder(self, folder_id: str, name: str, actor: str) -> FolderResult:
        folder = self.get_owned(folder_id, actor)
        if folder is None:
            return FolderResult(False, "文件夹不存在")
        ok, cleaned = clean_folder_name(name)
        if not ok:
            return FolderResult(False, cleaned)
        if cleaned == folder.name:
            return FolderResult(True, "文件夹未变更", folder_id=folder_id)
        if self._has_sibling(
            folder.user_id, folder.parent_folder_id, cleaned, exclude_id=folder_id
        ):
            return FolderResult(False, "同级已有同名文件夹")
        # The rule the commit applies, asked before any file moves.
        check_name(self.db, actor, folder.parent_folder_id, cleaned, exclude_folder=folder_id)

        old_rel = self._folder_rel(folder)
        parent_path = old_rel.rpartition("/")[0]
        new_rel = f"{parent_path}/{cleaned}" if parent_path else cleaned

        def record():
            row, *_ = self._lock_rows(actor, folder_id)
            row.name, row.updated_at = cleaned, utc_now()

        self._files(actor).move_locked("personal", old_rel, new_rel, record=record)
        self._audit_folder(actor, "user_folder.rename", folder_id, {"name": cleaned})
        return FolderResult(True, "已重命名", folder_id=folder_id)

    def move_folder(self, folder_id: str, new_parent_id: Optional[str], actor: str) -> FolderResult:
        with self._changing(actor):
            return self._move_folder(folder_id, new_parent_id, actor)

    def _move_folder(
        self, folder_id: str, new_parent_id: Optional[str], actor: str
    ) -> FolderResult:
        folder = self.get_owned(folder_id, actor)
        if folder is None:
            return FolderResult(False, "文件夹不存在")
        if new_parent_id == folder.parent_folder_id:
            return FolderResult(True, "未改动", folder_id=folder_id)

        parent = None
        if new_parent_id is not None:
            parent = self.get(new_parent_id)
            if parent is None or parent.user_id != folder.user_id:
                return FolderResult(False, "目标父文件夹不存在或跨用户")
            cur_id, seen = new_parent_id, set()
            while cur_id:
                if cur_id in seen:
                    return FolderResult(False, "文件夹层级非法")
                seen.add(cur_id)
                if cur_id == folder_id:
                    return FolderResult(False, "不能移动到自身或其子孙")
                cur = self.get(cur_id)
                cur_id = cur.parent_folder_id if cur is not None else None

        if self._has_sibling(folder.user_id, new_parent_id, folder.name, exclude_id=folder_id):
            return FolderResult(False, "目标位置已有同名文件夹")
        check_name(self.db, actor, new_parent_id, folder.name, exclude_folder=folder_id)

        old_rel = self._folder_rel(folder)
        parent_path = self._folder_rel(parent) if parent is not None else ""
        new_rel = f"{parent_path}/{folder.name}" if parent_path else folder.name

        def record():
            row, *_ = self._lock_rows(actor, folder_id, new_parent_id)
            row.parent_folder_id, row.updated_at = new_parent_id, utc_now()

        self._files(actor).move_locked("personal", old_rel, new_rel, record=record)
        self._audit_folder(actor, "user_folder.move", folder_id, {"new_parent_id": new_parent_id})
        return FolderResult(True, "已移动", folder_id=folder_id)

    def _collect_descendants(self, folder_id: str) -> List[str]:
        ids, stack = [folder_id], [folder_id]
        while stack:
            children = (
                self.db.query(UserFolder.folder_id)
                .filter(UserFolder.parent_folder_id == stack.pop(), UserFolder.deleted_at.is_(None))
                .all()
            )
            for (cid,) in children:
                ids.append(cid)
                stack.append(cid)
        return ids

    def delete_folder(self, folder_id: str, actor: str) -> Tuple[FolderResult, int]:
        with self._changing(actor):
            return self._delete_folder(folder_id, actor)

    def _delete_folder(self, folder_id: str, actor: str) -> Tuple[FolderResult, int]:
        folder = self.get_owned(folder_id, actor)
        if folder is None:
            return FolderResult(False, "文件夹不存在"), 0
        ids_to_delete = self._collect_descendants(folder_id)

        def record():
            lock_folder_owner(self.db, UserShadow, "user_id", actor)
            self.db.query(UserFolder).filter(
                UserFolder.folder_id.in_(ids_to_delete), UserFolder.deleted_at.is_(None)
            ).update({UserFolder.deleted_at: utc_now()}, synchronize_session=False)

        affected = self._files(actor).delete_tree_locked(
            "personal", self._folder_rel(folder), record=record
        )
        self._audit_folder(
            actor,
            "user_folder.delete",
            folder_id,
            {"cascaded_folder_ids": ids_to_delete, "artifacts_affected": affected},
        )
        return FolderResult(True, "文件夹已删除", folder_id=folder_id), affected

    def count_affected_artifacts(self, folder_id: str, user_id: str) -> int:
        folder = self.get_owned(folder_id, user_id)
        if folder is None:
            return 0
        prefix = namespace("users", user_id) + self._folder_rel(folder) + "/"
        return count_files(get_storage(), prefix)

    def _save_artifact(self, artifact_id, target_folder_id, actor, *, move):
        artifact = (
            self.db.query(Artifact)
            .filter(
                Artifact.artifact_id == artifact_id,
                Artifact.deleted_at.is_(None),
            )
            .first()
        )
        if artifact is None or artifact.user_id != actor or not is_personal_artifact(artifact):
            return FolderResult(False, "文件不存在")
        target = self.get_owned(target_folder_id, actor) if target_folder_id else None
        if target_folder_id and target is None:
            return FolderResult(False, "目标文件夹不存在")
        name = artifact.filename
        try:
            validate_key(name)
            if "/" in name:
                raise ValueError("文件名无效")
        except (TypeError, ValueError):
            return FolderResult(False, "文件名无效")
        path = "/".join(filter(None, [self._folder_rel(target) if target else "", name]))
        storage = get_storage()
        files = SpaceFiles(self.db, actor, storage)
        data = storage.download_bytes(artifact.storage_key)
        # Uploads are already mirrored into My Space, so saving one onto its own copy is a no-op.
        files.create("personal", path, data, idempotent=True)
        if move:
            artifact.deleted_at = utc_now()
            self.db.commit()
        return FolderResult(True, "已保存到文件夹", artifact_id=path)

    def move_artifact(self, artifact_id, target_folder_id, actor):
        return self._save_artifact(artifact_id, target_folder_id, actor, move=True)

    def copy_artifact(self, artifact_id, target_folder_id, actor):
        return self._save_artifact(artifact_id, target_folder_id, actor, move=False)

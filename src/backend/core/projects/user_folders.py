"""Personal project directory bindings and file operations."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from core.db.models import UserFolder, UserShadow
from core.db.repository import AuditLogRepository
from core.db.repository.folder import lock_folder_owner
from core.files.personal_operations import PersonalFileOperations
from core.files.storage import get_storage
from core.infra.time import utc_now
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


@dataclass
class FolderResult:
    ok: bool
    message: str
    folder_id: Optional[str] = None
    artifact_id: Optional[str] = None


def _sanitize_name(name: str) -> Tuple[bool, str]:
    cleaned = (name or "").strip()
    if not cleaned:
        return False, "文件夹名称不能为空"
    if len(cleaned) > 255:
        return False, "文件夹名称过长"
    if "/" in cleaned or "\\" in cleaned or any(ord(c) < 32 for c in cleaned) or cleaned in (".", ".."):
        return False, "文件夹名称非法（不能包含 / 或仅为 . / ..）"
    return True, cleaned


class UserFolderService(PersonalFileOperations):
    def __init__(self, db: Session):
        self.db = db
        self.audit = AuditLogRepository(db)

    def get(self, folder_id: str, *, lock: bool = False) -> Optional[UserFolder]:
        q = self.db.query(UserFolder).filter(UserFolder.folder_id == folder_id, UserFolder.deleted_at.is_(None))
        return q.populate_existing().with_for_update().first() if lock else q.first()

    def get_owned(self, folder_id: str, user_id: str) -> Optional[UserFolder]:
        folder = self.get(folder_id)
        return folder if folder is not None and folder.user_id == user_id else None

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
                "folder_id": f.folder_id, "user_id": f.user_id,
                "parent_folder_id": f.parent_folder_id, "name": f.name,
                "created_at": f.created_at.isoformat() if f.created_at else None, "children": [],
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
        return [{"folder_id": f.folder_id, "name": f.name, "parent_folder_id": f.parent_folder_id} for f in reversed(chain)]

    def _has_sibling(self, user_id: str, parent_id: Optional[str], name: str, *, exclude_id: Optional[str] = None) -> bool:
        parent_cond = UserFolder.parent_folder_id.is_(None) if parent_id is None else UserFolder.parent_folder_id == parent_id
        q = self.db.query(UserFolder).filter(
            UserFolder.user_id == user_id, parent_cond, UserFolder.name == name, UserFolder.deleted_at.is_(None)
        )
        if exclude_id is not None:
            q = q.filter(UserFolder.folder_id != exclude_id)
        return q.first() is not None

    def _audit_folder(self, actor: str, action: str, folder_id: str, details: Dict[str, Any]) -> None:
        self.audit.create({
            "user_id": actor, "action": action, "resource_type": "user_folder",
            "resource_id": folder_id, "details": details, "status": "success",
        })

    def _folder_rel(self, folder: UserFolder) -> str:
        names, cur, seen = [folder.name], folder.parent_folder_id, set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            if (row := self.get(cur)) is None:
                break
            names.append(row.name)
            cur = row.parent_folder_id
        return "/".join(reversed(names))

    def create_folder(self, user_id: str, parent_folder_id: Optional[str], name: str, actor: str) -> FolderResult:
        ok, cleaned = _sanitize_name(name)
        if not ok:
            return FolderResult(False, cleaned)
        lock_folder_owner(self.db, UserShadow, "user_id", user_id)
        if parent_folder_id is not None:
            parent = self.get(parent_folder_id, lock=True)
            if parent is None or parent.user_id != user_id:
                return FolderResult(False, "父文件夹不存在或不属于该用户")
        if self._has_sibling(user_id, parent_folder_id, cleaned):
            return FolderResult(False, "同级已有同名文件夹")
        if actor != user_id:
            return FolderResult(False, "无权创建该用户的文件夹")

        folder_id = f"ufld_{uuid.uuid4().hex[:16]}"
        folder = UserFolder(folder_id=folder_id, user_id=user_id, parent_folder_id=parent_folder_id, name=cleaned)
        from core.files.spaces.files import SpaceFiles

        path = self._folder_rel(folder)
        files = SpaceFiles(self.db, actor, get_storage())
        info = files.storage.stat_object(files.grant("personal").key(path))
        if info is None:
            files.mkdir("personal", path)
        elif not info.is_directory:
            from core.db.personal_file_names import conflict

            raise conflict()
        self.db.add(folder)
        self.db.commit()
        self._audit_folder(actor, "user_folder.create", folder_id, {"user_id": user_id, "parent": parent_folder_id, "name": cleaned})
        return FolderResult(True, "文件夹已创建", folder_id=folder_id)

    def rename_folder(self, folder_id: str, name: str, actor: str) -> FolderResult:
        lock_folder_owner(self.db, UserShadow, "user_id", actor)
        folder = self.get(folder_id, lock=True)
        if folder is None or folder.user_id != actor:
            return FolderResult(False, "文件夹不存在")
        ok, cleaned = _sanitize_name(name)
        if not ok:
            return FolderResult(False, cleaned)
        if cleaned == folder.name:
            return FolderResult(True, "文件夹未变更", folder_id=folder_id)
        if self._has_sibling(folder.user_id, folder.parent_folder_id, cleaned, exclude_id=folder_id):
            return FolderResult(False, "同级已有同名文件夹")

        old_rel = self._folder_rel(folder)
        parent_path = old_rel.rpartition("/")[0]
        new_rel = f"{parent_path}/{cleaned}" if parent_path else cleaned
        from core.files.spaces.files import SpaceFiles

        SpaceFiles(self.db, actor, get_storage()).move("personal", old_rel, new_rel)
        folder.name, folder.updated_at = cleaned, utc_now()
        self.db.commit()
        self._audit_folder(actor, "user_folder.rename", folder_id, {"name": cleaned})
        return FolderResult(True, "已重命名", folder_id=folder_id)

    def move_folder(self, folder_id: str, new_parent_id: Optional[str], actor: str) -> FolderResult:
        lock_folder_owner(self.db, UserShadow, "user_id", actor)
        folder = self.get(folder_id, lock=True)
        if folder is None or folder.user_id != actor:
            return FolderResult(False, "文件夹不存在")
        if new_parent_id == folder.parent_folder_id:
            return FolderResult(True, "未改动", folder_id=folder_id)

        parent = None
        if new_parent_id is not None:
            parent = self.get(new_parent_id, lock=True)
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

        old_rel = self._folder_rel(folder)
        parent_path = self._folder_rel(parent) if parent is not None else ""
        new_rel = f"{parent_path}/{folder.name}" if parent_path else folder.name
        from core.files.spaces.files import SpaceFiles

        SpaceFiles(self.db, actor, get_storage()).move("personal", old_rel, new_rel)
        folder.parent_folder_id, folder.updated_at = new_parent_id, utc_now()
        self.db.commit()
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
        lock_folder_owner(self.db, UserShadow, "user_id", actor)
        folder = self.get(folder_id, lock=True)
        if folder is None or folder.user_id != actor:
            return FolderResult(False, "文件夹不存在"), 0
        ids_to_delete = self._collect_descendants(folder_id)
        from core.files.spaces.files import SpaceFiles

        affected = int(SpaceFiles(self.db, actor, get_storage()).delete_tree("personal", self._folder_rel(folder)) or 0)
        self.db.query(UserFolder).filter(
            UserFolder.folder_id.in_(ids_to_delete), UserFolder.deleted_at.is_(None)
        ).update({UserFolder.deleted_at: utc_now()}, synchronize_session=False)
        self.db.commit()
        self._audit_folder(actor, "user_folder.delete", folder_id, {"cascaded_folder_ids": ids_to_delete, "artifacts_affected": affected})
        return FolderResult(True, "文件夹已删除", folder_id=folder_id), affected

    def count_affected_artifacts(self, folder_id: str, user_id: str) -> int:
        from core.files.spaces.access import namespace
        from core.files.spaces.tree import tree_entries

        folder = self.get_owned(folder_id, user_id)
        if folder is None:
            return 0
        prefix = namespace("users", user_id) + self._folder_rel(folder) + "/"
        return sum(not item.is_directory for item in tree_entries(get_storage(), prefix))

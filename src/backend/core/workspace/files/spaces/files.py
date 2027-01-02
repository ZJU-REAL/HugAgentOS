"""File operations within an authenticated space grant.

Moving and deleting also update the artifact rows that point at the files, and commit them.
A move copies first, commits the rows and only then removes the source, so a failure at any
point leaves the rows pointing at files that exist.

Every operation takes the account's space lock. The ``*_locked`` ones are for a caller that already
holds it (``leases.space_lock``), because its own rows change together with the files.
"""
import logging

from fastapi import HTTPException
from core.workspace.files.artifacts.space_rows import follow_move, forget
from core.workspace.files.spaces import quota
from core.workspace.files.spaces.access import require_grant
from core.workspace.files.spaces.leases import authorized_operation
from core.workspace.files.spaces.projects import project_using
from core.workspace.files.spaces.search import search_directory
from core.workspace.files.spaces.tree import copy_tree, delete_all, ensure_parents, remove_tree, tree_entries

logger = logging.getLogger(__name__)


class SpaceFiles:
    def __init__(self, db, actor, storage):
        self.db, self.actor, self.storage = db, actor, storage

    def grant(self, space, *, write=False):
        return require_grant(self.db, self.actor, space, write=write)

    def list(self, space, path="", *, cursor=None, limit=200, keyword=""):
        needle = keyword.strip().lower()
        if needle:
            # Like ``read``: a search may take many requests, and holds the lock for none of them.
            grant = self._current_grant(space)
            prefix = grant.key(path, directory=True)
            page = search_directory(self.storage, prefix, needle, cursor=cursor, limit=limit)
        else:
            grant, page = self._list_directory(space, path, cursor=cursor, limit=limit)
        entries = []
        for item in page.entries:
            if not item.key.startswith(grant.prefix):
                raise HTTPException(502, "Storage returned an invalid path")
            relative = item.key[len(grant.prefix):].rstrip("/")
            grant.key(relative)
            entries.append({
                "name": item.name, "path": relative, "is_directory": item.is_directory,
                "size": item.size, "modified_at": item.modified_at,
                "etag": item.etag, "version": item.version,
            })
        return {"space": grant.public(), "path": path, "entries": entries,
            "next_cursor": page.next_cursor}

    @authorized_operation
    def _current_grant(self, space):
        return self.grant(space)

    @authorized_operation
    def _list_directory(self, space, path, *, cursor, limit):
        grant = self.grant(space)
        prefix = grant.key(path, directory=True)
        return grant, self.storage.list_directory(prefix, cursor=cursor, limit=limit)

    def read(self, space, path):
        # The grant is read under the account's lock; the transfer does not hold it, or one
        # large download would stall every other file operation of the account.
        key, info = self.stat_file(space, path)
        return self.storage.download_bytes(key), info

    @authorized_operation
    def stat_file(self, space, path):
        """``(storage_key, info)`` of a readable file, with the same checks as ``read``."""
        return self._readable(space, path)

    def _readable(self, space, path):
        grant = self.grant(space)
        key = grant.key(path)
        info = self.storage.stat_object(key)
        if info is None or info.is_directory:
            raise HTTPException(404, "File not found")
        return key, info

    def occupied(self, space, path):
        """A file, directory marker or implicit directory already sits at ``path``."""
        return self._taken(self.grant(space).key(path))

    def _taken(self, key):
        return (self.storage.stat_object(key) is not None or self.storage.stat_object(key + "/") is not None
                or bool(self.storage.list_directory(key + "/", limit=1).entries))

    def _is_directory(self, key, info):
        """``info`` is ``stat_object(key)``; a directory may exist only as a marker or through its files."""
        marker = self.storage.stat_object(key + "/")
        return bool((info and info.is_directory) or (marker and marker.is_directory)
                    or self.storage.list_directory(key + "/", limit=2).entries)

    @authorized_operation
    def write(self, space, path, data):
        return self.write_locked(space, path, data)

    def write_locked(self, space, path, data):
        key = self._file_target(space, path, len(data))
        self.storage.upload_bytes(data, key)
        return {"path": path}

    @authorized_operation
    def copy_from(self, space, path, source_key, size, *, check_quota=True):
        return self.copy_from_locked(space, path, source_key, size, check_quota=check_quota)

    def copy_from_locked(self, space, path, source_key, size, *, check_quota=True):
        """Server-side copy of an object stored elsewhere (an upload snapshot); bytes never pass through us.

        ``check_quota=False`` only for a caller that already ran ``ensure_space_quota``.
        """
        key = self._file_target(space, path, size, check_quota=check_quota)
        self.storage.copy_object(source_key, key)
        return {"path": path}

    def _file_target(self, space, path, size, *, check_quota=True):
        grant = self.grant(space, write=True)
        key = grant.key(path)
        ensure_parents(self.storage, grant.prefix, key)
        existing = self.storage.stat_object(key)
        if self._is_directory(key, existing):
            raise HTTPException(409, "A directory exists at that path")
        if check_quota:
            quota.ensure_space_quota(self.db, self.storage, grant, size, replacing=existing.size if existing else 0)
        return key

    @authorized_operation
    def create(self, space, path, data, *, idempotent=False):
        grant = self.grant(space, write=True)
        key = grant.key(path)
        existing = self.storage.stat_object(key)
        if existing is not None:
            if idempotent and not existing.is_directory and existing.size == len(data) and self.storage.download_bytes(key) == data:
                return {"path": path}
            raise HTTPException(409, "目标位置已有同名文件，请更换文件名")
        return self.write_locked(space, path, data)

    @authorized_operation
    def mkdir(self, space, path):
        return self.mkdir_locked(space, path)

    def mkdir_locked(self, space, path):
        grant = self.grant(space, write=True)
        key = grant.key(path)
        if self.storage.stat_object(key) is not None:
            raise HTTPException(409, "A file exists at that path")
        ensure_parents(self.storage, grant.prefix, key)
        self.storage.make_directory(key + "/")
        return {"path": path}

    def ensure_directories_locked(self, space, paths):
        """Create the folders that do not exist yet; ValueError when a file is in the way."""
        grant = self.grant(space, write=True)
        checked = set()
        for path in sorted(paths):
            key = grant.key(path)
            entry = self.storage.stat_object(key)
            if entry is None:
                ensure_parents(self.storage, grant.prefix, key, checked=checked)
                self.storage.make_directory(key + "/")
            elif not entry.is_directory:
                raise ValueError("A file exists at the directory path")

    @authorized_operation
    def delete(self, space, path, *, directory=False):
        grant = self.grant(space, write=True)
        key = grant.key(path)
        if directory:
            try:
                self.storage.remove_directory(key + "/")
            except OSError as exc:
                raise HTTPException(409, "Directory is not empty") from exc
        else:
            self.storage.delete(key)
            forget(self.db, grant, path)
            self.db.commit()

    @authorized_operation
    def move(self, space, source, destination, *, record=None):
        """``record()`` changes the caller's own rows (a renamed folder's name) in the move's
        transaction, once the files are at ``destination``. When it raises, nothing has moved."""
        return self.move_locked(space, source, destination, record=record)

    def move_locked(self, space, source, destination, *, record=None):
        grant = self.grant(space, write=True)
        src, dst = grant.key(source), grant.key(destination)
        if src == dst:
            return {"path": destination}
        info = self.storage.stat_object(src)
        directory = self._is_directory(src, info)
        if info is None and not directory:
            raise HTTPException(404, "Source file not found")
        if directory and dst.startswith(src + "/"):
            raise HTTPException(400, "A directory cannot be moved into itself")
        if self._taken(dst):
            raise HTTPException(409, "Destination exists")
        ensure_parents(self.storage, grant.prefix, dst)
        entries = tree_entries(self.storage, src + "/") if directory else []
        try:
            if directory:
                copy_tree(self.storage, src + "/", dst + "/", entries)
            else:
                self.storage.copy_object(src, dst)
            if record is not None:
                record()
            follow_move(self.db, grant, source, destination, directory=directory)
            self.db.commit()
        except BaseException:
            self.db.rollback()
            self._discard(dst, directory)
            raise
        try:
            if directory:
                remove_tree(self.storage, src + "/", entries)
            else:
                self.storage.delete(src)
        except Exception:  # the rows already open the new copy; only a leftover stays behind
            logger.warning("Moved files were not removed from their old place", exc_info=True)
        return {"path": destination}

    def _discard(self, key, directory):
        """Remove the copy of a move that did not happen; the source is untouched."""
        try:
            if directory:
                delete_all(self.storage, key + "/")
            else:
                self.storage.delete(key)
        except Exception:
            logger.warning("Copy of an unfinished move was not removed", exc_info=True)

    @authorized_operation
    def copy(self, space, source, target_space, destination):
        return self.copy_locked(space, source, target_space, destination)

    def copy_locked(self, space, source, target_space, destination):
        origin = self.grant(space)
        target = self.grant(target_space, write=True)
        src, dst = origin.key(source), target.key(destination)
        if dst == src or dst.startswith(src + "/"):
            raise HTTPException(400, "Invalid copy destination")
        ensure_parents(self.storage, target.prefix, dst)
        if self._taken(dst):
            raise HTTPException(409, "Destination exists")
        info = self.storage.stat_object(src)
        children = self.storage.list_directory(src + "/", limit=1).entries
        if (info and info.is_directory) or self.storage.stat_object(src + "/") or children:
            entries = tree_entries(self.storage, src + "/")
            quota.ensure_space_quota(self.db, self.storage, target,
                sum(item.size or 0 for item in entries if not item.is_directory))
            copy_tree(self.storage, src + "/", dst + "/", entries)
            return {"path": destination, "files": sum(not item.is_directory for item in entries)}
        if info is None:
            raise HTTPException(404, "Source file not found")
        quota.ensure_space_quota(self.db, self.storage, target, info.size or 0)
        self.storage.copy_object(src, dst)
        return {"path": destination, "files": 1}

    @authorized_operation
    def delete_directory(self, space, path):
        """Delete a folder with everything in it, from the file manager.

        A project's working folder is refused here: deleting the project removes it together
        with the project's own records.
        """
        grant = self.grant(space, write=True)
        key = grant.key(path)
        prefix = key + "/"
        project = project_using(self.db, grant, prefix)
        if project is not None:
            raise HTTPException(409, f"该文件夹是项目「{project.name}」的工作目录，请在项目中删除")
        marker = self.storage.stat_object(prefix) or self.storage.stat_object(key)
        if (marker is None or not marker.is_directory) and not self.storage.list_directory(prefix, limit=1).entries:
            raise HTTPException(404, "文件夹不存在")
        return self.delete_tree_locked(space, path)

    def delete_tree_locked(self, space, path, *, record=None):
        """``record()`` changes the caller's own rows in the same transaction as the cards."""
        grant = self.grant(space, write=True)
        count = delete_all(self.storage, grant.key(path) + "/")
        if record is not None:
            record()
        forget(self.db, grant, path, directory=True)
        self.db.commit()
        return count

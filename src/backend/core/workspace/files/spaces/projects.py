"""Resolve project bindings into object-storage paths."""
import math
import mimetypes
from typing import NamedTuple
from urllib.parse import quote_plus, urlencode

from fastapi import HTTPException
from core.foundation.db.models import Project, UserFolder
from core.workspace.files import edition
from core.workspace.files.spaces.access import namespace
from core.workspace.files.spaces.tree import listing
from core.workspace.files.storage.entries import validate_key

_MAX_ENTRIES = 10000

def folder_path(db, model, owner_filter, folder_id):
    parts, visited = [], set()
    while folder_id:
        if folder_id in visited:
            raise HTTPException(409, "文件夹层级无效")
        visited.add(folder_id)
        row = db.query(model).filter_by(**owner_filter, folder_id=folder_id, deleted_at=None).first()
        if row is None:
            raise HTTPException(409, "项目文件夹不存在")
        name = validate_key(row.name)
        if "/" in name:
            raise HTTPException(409, "文件夹名称无效")
        parts.append(name)
        folder_id = row.parent_folder_id
    return "/".join(reversed(parts))


class ProjectLocation(NamedTuple):
    space: str
    path: str  # the project's folder in the space
    root: str  # the storage prefix of that folder

    @property
    def space_root(self) -> str:
        return self.root.removesuffix(self.path + "/")


def project_location(db, project) -> ProjectLocation:
    if project.kind == "personal" and project.linked_folder_id:
        path = folder_path(db, UserFolder, {"user_id": project.owner_user_id}, project.linked_folder_id)
        root = namespace("users", project.owner_user_id) + path + "/"
        return ProjectLocation("personal", path, root)
    location = edition.project_location(db, project)
    if location is not None:
        return ProjectLocation(*location)
    raise HTTPException(409, "项目未绑定文件目录")


def source_path(relative):
    """A validated path inside a project."""
    try:
        return validate_key(relative)
    except ValueError as exc:
        raise HTTPException(400, "源码路径必须是项目内相对路径") from exc


def source_key(db, project, relative):
    relative = source_path(relative)
    return project_location(db, project).root + relative


def _content_url(location):
    """The download address of the project's folder; a file adds its quoted path."""
    query = {"space": location.space, "path": location.path + "/"}
    return "/v1/myspace/content?" + urlencode(query)


def _file_item(location, item, content_url):
    relative = item.key[len(location.root) :]
    return {
        "id": relative, "artifact_id": relative, "name": relative,
        "title": item.name, "size_bytes": item.size,
        "mime_type": mimetypes.guess_type(item.name)[0] or "application/octet-stream",
        "type": "other",
        "folder_path": relative.rpartition("/")[0],
        "download_url": content_url + quote_plus(relative),
        "storage_key": item.key, "created_at": item.modified_at,
    }


def project_entry(db, project, storage, relative):
    """One file of ``project_entries``, or None."""
    location = project_location(db, project)
    item = storage.stat_object(location.root + source_path(relative))
    if item is None or item.is_directory:
        return None
    return _file_item(location, item, _content_url(location))


def project_entries(db, project, storage):
    location = project_location(db, project)
    root, content_url = location.root, _content_url(location)
    overflow = HTTPException(413, "项目文件数量超过限制")
    entries = []
    for items in listing(storage, root, limit=_MAX_ENTRIES, overflow=overflow, invalid="存储服务返回了无效路径"):
        for item in items:
            validate_key(item.key[len(root):], directory=item.is_directory)
        entries.extend(_file_item(location, item, content_url) for item in items if not item.is_directory)
        if len(entries) + sum(item.is_directory for item in items) > _MAX_ENTRIES:
            raise overflow
    return sorted(entries, key=lambda item: item["name"])


def project_bytes(db, project, storage):
    """Bytes in a project's folder.

    A folder too large to list (one ``npm install`` is enough) is measured up to the listing
    limit, so the figure is then a lower bound: opening the project and saving its rules must
    not fail over a number.
    """
    total = seen = 0
    for items in listing(storage, project_location(db, project).root, limit=math.inf, overflow=None):
        total += sum(item.size or 0 for item in items if not item.is_directory)
        seen += len(items)
        if seen > _MAX_ENTRIES:
            break
    return total


def project_using(db, grant, prefix):
    """The live project whose working folder is ``prefix`` or sits inside it, if any."""
    query = db.query(Project).filter(Project.deleted_at.is_(None))
    if grant.kind == "personal":
        query = query.filter(Project.kind == "personal", Project.owner_user_id == grant.owner_id,
            Project.linked_folder_id.isnot(None))
    else:
        query = edition.organization_projects(query, Project, grant.owner_id)
        if query is None:
            return None
    for project in query.all():
        try:
            root = project_location(db, project).root
        except HTTPException:
            continue  # a broken binding points at no folder, so there is nothing to protect
        if root.startswith(prefix):
            return project
    return None

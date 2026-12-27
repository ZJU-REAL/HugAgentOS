"""Resolve project bindings into object-storage paths."""
from urllib.parse import urlencode
import math
import mimetypes
from fastapi import HTTPException
from core.db.models import UserFolder
from core.files.spaces.access import namespace
from core.files.spaces.tree import walk
from core.files.storage.entries import validate_key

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


def project_location(db, project):
    if project.kind == "personal" and project.linked_folder_id:
        path = folder_path(db, UserFolder, {"user_id": project.owner_user_id}, project.linked_folder_id)
        return "personal", path, namespace("users", project.owner_user_id) + path + "/"
    from core.files.edition import project_location as edition_location
    location = edition_location(db, project)
    if location is not None:
        return location
    raise HTTPException(409, "项目未绑定文件目录")


def source_path(relative):
    """A validated path inside a project."""
    try:
        return validate_key(relative)
    except ValueError as exc:
        raise HTTPException(400, "源码路径必须是项目内相对路径") from exc


def source_key(db, project, relative):
    relative = source_path(relative)
    return project_location(db, project)[2] + relative


def _file_item(location, item):
    space, path, root = location
    relative = item.key[len(root):]
    return {
        "id": relative, "artifact_id": relative, "name": relative,
        "title": item.name, "size_bytes": item.size,
        "mime_type": mimetypes.guess_type(item.name)[0] or "application/octet-stream",
        "type": "other",
        "folder_path": relative.rpartition("/")[0],
        "download_url": "/v1/myspace/content?" + urlencode({"space": space, "path": path + "/" + relative}),
        "storage_key": item.key, "created_at": item.modified_at,
    }


def project_entry(db, project, storage, relative):
    """One file of ``project_entries``, or None."""
    location = project_location(db, project)
    item = storage.stat_object(location[2] + source_path(relative))
    return None if item is None or item.is_directory else _file_item(location, item)


def project_entries(db, project, storage):
    location = project_location(db, project)
    root = location[2]
    overflow = HTTPException(413, "项目文件数量超过限制")
    entries = []
    for items in walk(storage, root, limit=_MAX_ENTRIES, overflow=overflow, invalid="存储服务返回了无效路径"):
        for item in items:
            validate_key(item.key[len(root):], directory=item.is_directory)
        entries.extend(_file_item(location, item) for item in items if not item.is_directory)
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
    for items in walk(storage, project_location(db, project)[2], limit=math.inf, overflow=None):
        total += sum(item.size or 0 for item in items if not item.is_directory)
        seen += len(items)
        if seen > _MAX_ENTRIES:
            break
    return total


def project_using(db, grant, prefix):
    """The live project whose working folder is ``prefix`` or sits inside it, if any."""
    from core.db.models import Project
    query = db.query(Project).filter(Project.deleted_at.is_(None))
    if grant.kind == "personal":
        query = query.filter(Project.kind == "personal", Project.owner_user_id == grant.owner_id,
            Project.linked_folder_id.isnot(None))
    else:
        from core.files.edition import organization_projects

        query = organization_projects(query, Project, grant.owner_id)
        if query is None:
            return None
    for project in query.all():
        try:
            root = project_location(db, project)[2]
        except HTTPException:
            continue  # a broken binding points at no folder, so there is nothing to protect
        if root.startswith(prefix):
            return project
    return None

"""Files in a project's mounted directory."""
import os
from typing import NamedTuple

from core.files.spaces.projects import project_bytes, project_entries, project_entry
from core.files.storage import get_storage


class ProjectFileListing(NamedTuple):
    items: list[dict]
    total: int


def page_project_files(items, *, folder="", query=None, offset=0, limit=100):
    """One page of a project's file inventory, for a list that loads as it scrolls.

    ``limit=None`` keeps the old unpaged answer: every file and the total.

    Without ``query`` the page holds the files directly inside ``folder`` and, on the
    first page, its direct subfolders with how many files each holds in total; a
    folder's contents are asked for when it is opened. With ``query`` the page holds
    every file whose path contains it, from all folders, and no folders.
    """
    if limit is None:
        return {"items": items, "total": len(items)}
    folder = folder.strip("/")
    query = (query or "").strip()
    folders = []
    if query:
        needle = query.lower()
        matches = [item for item in items if needle in item["name"].lower()]
    else:
        matches = [item for item in items if (item.get("folder_path") or "") == folder]
        if offset == 0:
            prefix = folder + "/" if folder else ""
            counts = {}
            for item in items:
                parent = item.get("folder_path") or ""
                if parent == folder or not parent.startswith(prefix):
                    continue
                child = parent[len(prefix):].split("/", 1)[0]
                counts[child] = counts.get(child, 0) + 1
            folders = [{"path": prefix + name, "name": name, "file_count": count}
                       for name, count in sorted(counts.items())]
    end = offset + limit
    return {
        "items": matches[offset:end], "total": len(matches), "folders": folders,
        "next_offset": end if end < len(matches) else None, "file_count": len(items),
    }


class ProjectFileService:
    def __init__(self, db):
        self.db = db

    @staticmethod
    def matches_scope(project, scope):
        from core.files.edition import matches_scope
        return matches_scope(project, scope)

    def list_files(self, project, *, limit=None):
        items = project_entries(self.db, project, get_storage())
        return ProjectFileListing(items if limit is None else items[:limit], len(items))

    def capacity_used(self, project, items=None):
        if project.kind == "local":
            return 0  # its files stay on the user's machine and use no cloud quota
        if items is None:
            return project_bytes(self.db, project, get_storage())
        return sum(item["size_bytes"] for item in items)

    @staticmethod
    def capacity_limit():
        try:
            return max(1, int(os.getenv("PROJECT_FILE_CAPACITY_BYTES", str(200 * 1024 * 1024))))
        except ValueError:
            return 200 * 1024 * 1024

    def upload(self, project, user_id, file_bytes, filename, mime_type=None):
        from core.projects.source import ProjectSourceService
        ProjectSourceService(self.db).write_files(
            project.project_id, user_id, [(filename, file_bytes)],
        )
        return project_entry(self.db, project, get_storage(), filename)

    def delete(self, project_id, actor, path):
        from core.projects.source import ProjectSourceService
        from core.files.spaces.files import SpaceFiles
        from core.files.spaces.projects import project_location
        project = ProjectSourceService(self.db).authorized_project(project_id, actor, write=True, lock=False)
        space, root, _ = project_location(self.db, project)
        SpaceFiles(self.db, actor, get_storage()).delete(space, root + "/" + path)

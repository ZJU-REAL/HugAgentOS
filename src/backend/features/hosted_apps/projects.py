"""Idempotent source-project provisioning for hosted declarative MCPs."""

from __future__ import annotations

import json

from core.foundation.auth.edition import resolve_project_permission
from core.foundation.db.models import ChatSession, Project, UserFolder
from core.foundation.infra.time import utc_now
from core.workspace.projects.source import ProjectSourceService
from fastapi import HTTPException
from features.hosted_apps.store import application_sources, owned_application
from sqlalchemy import insert, select

SOURCE_PATH = "mcp.json"


class ApplicationProjectService:
    def __init__(self, db, engine):
        self.db, self.engine = db, engine

    def editor(self, app_id, owner, chat_id=""):
        from features.hosted_apps.publication import publication_lock
        with publication_lock(self.engine, app_id):
            project, app = self.ensure(app_id, owner)
            self.bind_chat(project, owner, chat_id)
            source = self.source(project, owner)
            return {
                "app_id": app_id, "project_id": project.project_id, "project_name": project.name,
                "source_path": SOURCE_PATH, "definition": self.decode_draft(source["content"]),
                "content": source["content"], "published_definition": json.loads(self.encode(app)),
                "revision": source["revision"], "tables": app["tables"], "chat_id": self.edit_chat(project, owner),
            }

    def ensure(self, app_id, owner):
        with self.engine.connect() as conn:
            app = owned_application(conn, app_id, owner)
            binding = conn.execute(select(application_sources).where(application_sources.c.app_id == app_id)).mappings().first()
        project_id = binding["project_id"] if binding else "amcp_" + app_id
        self.db.expire_all()
        project = self.db.get(Project, project_id)
        if binding or project:
            if not project or project.deleted_at is not None:
                raise HTTPException(409, "MCP source project has been deleted")
            if resolve_project_permission(self.db, owner, project) not in ("edit", "admin"):
                raise HTTPException(403, "MCP source project is not editable")
            if (project.extra_data or {}).get("hosted_app_id") != app_id:
                raise HTTPException(409, "MCP source project identity conflict")
        else:
            project = self._provision(app, owner, project_id)
        if not binding:
            with self.engine.begin() as conn:
                conn.execute(insert(application_sources).values(app_id=app_id, project_id=project.project_id))
        files = ProjectSourceService(self.db)
        try:
            files.read(project.project_id, owner, SOURCE_PATH)
        except HTTPException as error:
            if error.status_code != 404:
                raise
            files.write_files(project.project_id, owner, [(SOURCE_PATH, self.encode(app))], revisions={SOURCE_PATH: ""})
        return project, app

    def bind_chat(self, project, owner, chat_id):
        if not chat_id:
            return
        chat = self.db.get(ChatSession, chat_id)
        if chat is None:
            return
        if chat.user_id != owner or chat.deleted_at is not None:
            raise HTTPException(403, "MCP editing requires your own active conversation")
        if any((chat.extra_data or {}).get(k) for k in ("plan_chat", "workflow_chat")) or chat.project_id not in (None, project.project_id):
            return
        chat.project_id = project.project_id
        chat.extra_data = {**(chat.extra_data or {}), "site_chat": True}
        self.db.commit()

    def edit_chat(self, project, owner):
        chat = (
            self.db.query(ChatSession)
            .filter_by(project_id=project.project_id, user_id=owner, deleted_at=None, archived=False)
            .filter(ChatSession.extra_data["site_chat"].as_boolean().is_(True))
            .order_by(ChatSession.updated_at.desc())
            .first()
        )
        return chat.chat_id if chat else None

    def _provision(self, app, owner, project_id):
        from core.foundation.db.repository import AuditLogRepository
        from core.workspace.files.spaces.folders import UserFolderService

        folder_name = "MCP-" + app["id"]
        folder = self.db.query(UserFolder).filter_by(
            user_id=owner, parent_folder_id=None, name=folder_name, deleted_at=None,
        ).first()
        if folder is None:
            result = UserFolderService(self.db).create_folder(owner, None, folder_name, owner)
            if not result.ok:
                raise HTTPException(409, result.message)
            folder = self.db.get(UserFolder, result.folder_id)
        if self.db.query(Project).filter(Project.linked_folder_id == folder.folder_id, Project.deleted_at.is_(None)).first():
            raise HTTPException(409, "MCP source folder is already bound to another project")
        now = utc_now()
        aid = app["id"]
        project = Project(
            project_id=project_id, name=f"{app['title'][:100]} · {aid[:8]}",
            description="Hosted MCP source project", kind="personal", owner_user_id=owner,
            linked_folder_id=folder.folder_id, extra_data={"hosted_app_id": aid},
            instructions=(
                f"This project edits hosted MCP application {aid}. "
                f"Read mcp.json and manage_application(action='source', app_id='{aid}') before editing. "
                f"Edit mcp.json tools, then publish with manage_application(action='publish_project', app_id='{aid}'). "
                "Preserve app_id and version. Publication advances version automatically. "
                "This service supports database query tools, not arbitrary server code."
            ),
            created_at=now, updated_at=now, last_activity_at=now,
        )
        self.db.add(project)
        self.db.commit()
        AuditLogRepository(self.db).create({
            "user_id": owner, "action": "project.created", "resource_type": "project",
            "resource_id": project_id, "details": {"kind": "personal", "hosted_app_id": aid}, "status": "success",
        })
        return project

    @staticmethod
    def decode_draft(content):
        try:
            return json.loads(content)
        except ValueError:
            return None

    @staticmethod
    def encode(app):
        return (json.dumps({"app_id": app["id"], "version": app["mcp_version"], "tools": app["tools"]}, ensure_ascii=False, indent=2) + "\n").encode()

    def source(self, project, owner):
        return ProjectSourceService(self.db).read(project.project_id, owner, SOURCE_PATH)

    def sync(self, project, owner, app_id, revision):
        with self.engine.connect() as conn:
            app = owned_application(conn, app_id, owner)
        return ProjectSourceService(self.db).write_files(project.project_id, owner, [(SOURCE_PATH, self.encode(app))], revisions={SOURCE_PATH: revision})

"""Local source projects for cloud-hosted desktop sites."""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import HTTPException

_CLOUD_KEYS = ("cloud_subject", "cloud_base")


def _strip_cloud(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k not in _CLOUD_KEYS}


def _collect_entries(saved_list, root: Path, cloud: str, subject: str, extra: dict) -> list[dict]:
    out = []
    for saved in saved_list:
        if (saved.get("cloud_base"), saved.get("cloud_subject")) != (cloud, subject):
            continue
        raw_source = saved.get("source_dir", "")
        source = Path(raw_source)
        if (
            raw_source
            and source.is_absolute()
            and source.is_dir()
            and source.resolve().is_relative_to(root)
        ):
            out.append({**saved, **extra})
    return out


def _prune_identity(rows, identity: tuple) -> None:
    for obj in rows:
        prev = dict(obj.extra_data or {})
        old = prev.get("desktop_sites", [])
        kept = [
            e
            for e in old
            if (e.get("cloud_base"), e.get("cloud_subject"), e.get("site_id")) != identity
        ]
        if len(kept) != len(old):
            obj.extra_data = {**prev, "desktop_sites": kept}


def require_local():
    from core.foundation.config.local_mode import local_mode_enabled

    if not local_mode_enabled():
        raise HTTPException(403, "站点源码仅在本机模式下可用")


def prepare_project(user_id: str, title: str, project_id: str = "") -> dict:
    require_local()
    from core.foundation.db.engine import SessionLocal
    from core.workspace.projects.edition import ProjectService
    from core.workspace.projects.source import ProjectSourceService
    from core.workspace.sandbox.path_rules.paths import WORKSPACE

    with SessionLocal() as db:
        if project_id:
            project = ProjectSourceService(db).authorized_project(project_id, user_id, write=True)
            if project.kind != "local":
                raise HTTPException(409, "请选择本地文件夹项目")
            root = Path((project.extra_data or {}).get("local", {}).get("path", ""))
            if not root.is_absolute() or not root.is_dir():
                raise HTTPException(409, "本地项目文件夹不存在")
        else:
            root = Path(WORKSPACE) / "projects" / ("site-" + uuid.uuid4().hex[:12])
            root.mkdir(parents=True, exist_ok=False)
            project = ProjectService(db).create_local(
                user_id,
                ((title or "站点").strip()[:90] + "-" + root.name[-6:]),
                str(root.resolve()),
            )
        return {
            "project_id": project.project_id,
            "project_name": project.name,
            "source_dir": str(root.resolve()),
        }


def current_cloud() -> tuple[str, str]:
    from core.capabilities.manifest_protocol import token_subject
    from features.desktop.bridge.identity import get_state

    state = get_state() or {}
    return (
        str(state.get("cloud_base") or "").rstrip("/"),
        token_subject(str(state.get("token") or "")) or "",
    )


def _entries(db, user_id):
    from core.foundation.auth.edition import resolve_project_permission
    from core.foundation.db.models import ChatSession, Project
    from features.sites.desktop_publish import _session_workspace_root

    cloud, subject = current_cloud()
    if not cloud or not subject:
        return []
    result = []
    for project in (
        db.query(Project)
        .filter(
            Project.kind == "local", Project.owner_user_id == user_id, Project.deleted_at.is_(None)
        )
        .all()
    ):
        if resolve_project_permission(db, user_id, project) not in ("edit", "admin"):
            continue
        raw_root = (project.extra_data or {}).get("local", {}).get("path", "")
        if raw_root and Path(raw_root).is_absolute():
            result.extend(
                _collect_entries(
                    (project.extra_data or {}).get("desktop_sites", []),
                    Path(raw_root).resolve(),
                    cloud,
                    subject,
                    {"project_id": project.project_id, "project_name": project.name},
                )
            )
    for chat in (
        db.query(ChatSession)
        .filter(
            ChatSession.user_id == user_id,
            ChatSession.project_id.is_(None),
            ChatSession.deleted_at.is_(None),
            ChatSession.extra_data["desktop_sites"].as_string().is_not(None),
        )
        .all()
    ):
        result.extend(
            _collect_entries(
                (chat.extra_data or {}).get("desktop_sites", []),
                Path(_session_workspace_root(chat.chat_id)).resolve(),
                cloud,
                subject,
                {"project_id": "", "project_name": "", "chat_id": chat.chat_id},
            )
        )
    return result if current_cloud() == (cloud, subject) else []


def list_sources(user_id: str) -> list[dict]:
    require_local()
    from core.foundation.db.engine import SessionLocal

    with SessionLocal() as db:
        return [_strip_cloud(e) for e in _entries(db, user_id)]


def save_receipt(user_id: str, chat_id: str, context: dict, published: dict, cloud_base: str):
    require_local()
    from core.foundation.db.engine import SessionLocal
    from core.foundation.db.models import ChatSession, Project
    from core.foundation.db.write_locks import reserve_sqlite_writer
    from core.workspace.projects.source import ProjectSourceService

    cloud, subject = current_cloud()
    if cloud != cloud_base.rstrip("/") or not subject:
        raise ValueError("站点发布账号已变化，未保存本机关联")
    validated = validate_source(user_id, chat_id, context["source_dir"], context["publish_dir"])
    if (validated.get("project_id") or "") != (context.get("project_id") or ""):
        raise ValueError("建站会话的项目已变化")
    with SessionLocal() as db:
        reserve_sqlite_writer(db)
        project_id = context.get("project_id") or ""
        project = (
            ProjectSourceService(db).authorized_project(project_id, user_id, write=True)
            if project_id
            else None
        )
        chat = (
            db.query(ChatSession).filter(ChatSession.chat_id == chat_id).with_for_update().first()
        )
        if chat is None or chat.user_id != user_id or chat.deleted_at is not None:
            raise ValueError("建站会话不可用")
        if (chat.project_id or "") != project_id:
            raise ValueError("建站会话的项目已变化")
        raw_url = str(published.get("url") or "")
        receipt = {
            **validated,
            "project_id": project_id,
            "cloud_base": cloud,
            "cloud_subject": subject,
            "site_id": published["site_id"],
            "title": published.get("title") or (project.name if project else chat.title) or "站点",
            "url": cloud + raw_url if raw_url.startswith("/site/") else raw_url,
            "version": published.get("version"),
            "chat_id": chat_id,
        }
        identity = (cloud, subject, published["site_id"])
        _prune_identity(
            db.query(Project)
            .filter(Project.kind == "local", Project.owner_user_id == user_id)
            .all(),
            identity,
        )
        _prune_identity(
            db.query(ChatSession)
            .filter(
                ChatSession.user_id == user_id,
                ChatSession.extra_data["desktop_sites"].as_string().is_not(None),
            )
            .all(),
            identity,
        )
        owner = project if project is not None else chat
        meta = dict(owner.extra_data or {})
        owner.extra_data = {**meta, "desktop_sites": [*meta.get("desktop_sites", []), receipt]}
        chat.extra_data = {**(chat.extra_data or {}), "desktop_site_edit": published["site_id"]}
        if current_cloud() != (cloud, subject):
            raise ValueError("站点发布账号已变化，未保存本机关联")
        db.commit()


def open_editor(user_id: str, site_id: str) -> dict:
    require_local()
    from core.foundation.db.engine import SessionLocal
    from core.foundation.db.models import ChatSession, Project
    from core.foundation.db.write_locks import reserve_sqlite_writer

    with SessionLocal() as db:
        reserve_sqlite_writer(db)
        matches = [e for e in _entries(db, user_id) if e["site_id"] == site_id]
        if len(matches) != 1:
            raise HTTPException(404, "这台电脑没有该站点可编辑的源码")
        entry = matches[0]
        chat = db.get(ChatSession, entry.get("chat_id") or "")
        if not entry.get("project_id"):
            if (
                not chat
                or chat.user_id != user_id
                or chat.deleted_at is not None
                or chat.project_id
            ):
                raise HTTPException(404, "站点的原建站会话不可用")
            chat.extra_data = {**(chat.extra_data or {}), "desktop_site_edit": site_id}
            chat.archived = False
            db.commit()
            return _strip_cloud(entry)
        if (
            chat is None
            or chat.user_id != user_id
            or chat.deleted_at is not None
            or chat.project_id != entry["project_id"]
        ):
            chat = ChatSession(
                chat_id="chat_" + uuid.uuid4().hex,
                user_id=user_id,
                project_id=entry["project_id"],
                title=entry["title"],
            )
            db.add(chat)
        chat.extra_data = {**(chat.extra_data or {}), "desktop_site_edit": site_id}
        chat.archived = False
        project = db.get(Project, entry["project_id"])
        meta = dict(project.extra_data or {})
        identity = (entry["cloud_base"], entry["cloud_subject"], site_id)
        meta["desktop_sites"] = [
            (
                {**s, "chat_id": chat.chat_id}
                if (s.get("cloud_base"), s.get("cloud_subject"), s.get("site_id")) == identity
                else s
            )
            for s in meta.get("desktop_sites", [])
        ]
        project.extra_data = meta
        db.commit()
        return {**_strip_cloud(entry), "chat_id": chat.chat_id}


def validate_source(user_id: str, chat_id: str, source: str, publish_dir: str) -> dict:
    require_local()
    from core.foundation.db.engine import SessionLocal
    from core.foundation.db.models import ChatSession
    from core.workspace.projects.source import ProjectSourceService
    from features.sites.desktop_publish import _session_workspace_root
    from features.sites.packaging import resolve_project_context

    with SessionLocal() as db:
        chat = db.get(ChatSession, chat_id)
        if not chat or chat.user_id != user_id or chat.deleted_at is not None:
            raise HTTPException(403, "站点发布需要当前用户的有效会话")
    project_id, project_dir = resolve_project_context(chat_id, user_id)
    if project_id and project_dir:
        with SessionLocal() as db:
            if (
                ProjectSourceService(db).authorized_project(project_id, user_id, write=True).kind
                != "local"
            ):
                raise ValueError("桌面站点必须使用本地项目")
        root = Path(project_dir).resolve()
    else:
        root = Path(_session_workspace_root(chat_id) or "").resolve()
    paths = [Path(source), Path(publish_dir)]
    for path in paths:
        if not path.is_absolute() or not path.is_dir() or not path.resolve().is_relative_to(root):
            raise ValueError(f"站点源码和构建产物必须位于 {root} 内，当前传入的是 {path}。")
    return {
        "project_id": project_id,
        "source_dir": str(paths[0].resolve()),
        "publish_dir": str(paths[1].resolve()),
    }

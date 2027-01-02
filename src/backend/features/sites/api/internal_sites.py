"""Internal site-publishing endpoint — callback target for the ``site_publish`` MCP plugin."""

from __future__ import annotations

import asyncio
import logging
from typing import List, Optional, Tuple

from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Header, HTTPException
from features.sites.api.internal_site_auth import _check_internal_token
from features.sites.constants import BUILD_SOURCE_EXCLUDES, DENIED_MESSAGE, SITE_SOURCE_EXCLUDES
from features.sites.edition import SitePublishScopeFields, site_scope_ref
from features.sites.packaging import pack_and_fetch_dir, resolve_project_context
from features.sites.permission import sites_enabled_for
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/internal/sites", tags=["internal-sites"])


class ListBody(BaseModel):
    user_id: str = ""
    chat_id: str = ""
    limit: int = Field(10, description="最多返回多少个站点", ge=1, le=50)


class PublishBody(SitePublishScopeFields):
    src_dir: str = Field(
        "",
        description="沙箱里的站点根目录（在 /workspace/ 下）。项目模式下可留空，后端自动定位到项目文件夹。",
    )
    source_dir: str = Field(
        "", description="构建型站点（React/Vite 等）的源码工程目录。静态站不传。"
    )
    title: str = ""
    slug: str = ""
    site_id: str = ""
    description: str = ""
    user_id: str = ""
    chat_id: str = ""


def _resolve_target_site_id(project_id: str, user_id: str) -> str:
    if not project_id:
        return ""
    from core.foundation.db.engine import SessionLocal
    from features.sites.models import Site
    from features.sites.service import SiteService

    with SessionLocal() as db:
        rows = (
            db.query(Site.site_id)
            .filter(Site.project_id == project_id, Site.deleted_at.is_(None))
            .limit(2)
            .all()
        )
        if len(rows) > 1:
            raise HTTPException(409, "项目关联多个站点，请明确指定 site_id")
        if rows:
            SiteService(db).get_owned(rows[0][0], user_id, required="edit")
            return rows[0][0]
        return ""


def _mirror_files_to_project_folder(
    project_id: str, user_id: str, files: List[Tuple[str, bytes]]
) -> None:
    if not project_id or not files:
        return
    from core.foundation.db.engine import SessionLocal
    from core.workspace.projects.source import ProjectSourceService

    with SessionLocal() as db:
        ProjectSourceService(db).write_files(project_id, user_id, files)


def _ensure_project_for_site(site_id: str, user_id: str, title: str) -> Optional[str]:
    if not site_id:
        return None
    try:
        from core.foundation.db.engine import SessionLocal
        from core.foundation.db.models import Project
        from core.workspace.projects.edition import ProjectService
        from features.sites.edition import site_management_permission
        from features.sites.models import Site

        with SessionLocal() as db:
            site = db.query(Site).filter(Site.site_id == site_id).first()
            if site is None or site_management_permission(db, site, user_id) not in (
                "edit",
                "admin",
            ):
                return None
            if (
                site.project_id
                and db.query(Project.project_id)
                .filter(
                    Project.project_id == site.project_id,
                    Project.deleted_at.is_(None),
                )
                .first()
            ):
                return site.project_id
            name = (title or site.title or "站点").strip()[:200] or "站点"
            proj = ProjectService(db).create_personal(
                user_id, name=name, description="对话建站源码工程（发布后可继续编辑）"
            )
            site.project_id = proj.project_id
            db.commit()
            return proj.project_id
    except Exception:  # noqa: BLE001
        logger.warning("[internal-sites] ensure project for site failed", exc_info=True)
        return None


def _bind_chat_to_project(chat_id: str, project_id: str, user_id: str) -> None:
    if not (chat_id and project_id):
        return
    try:
        from core.foundation.db.engine import SessionLocal
        from core.foundation.db.models import ChatSession

        with SessionLocal() as db:
            sess = (
                db.query(ChatSession)
                .filter(ChatSession.chat_id == chat_id, ChatSession.user_id == user_id)
                .first()
            )
            if sess is not None and not sess.project_id:
                sess.project_id = project_id
                db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("[internal-sites] bind chat to project failed", exc_info=True)


def _project_root_has_package_json(project_id: str, user_id: str) -> bool:
    if not project_id:
        return False
    from core.foundation.db.engine import SessionLocal
    from core.workspace.projects.source import ProjectSourceService

    with SessionLocal() as db:
        try:
            ProjectSourceService(db).read_bytes(project_id, user_id, "package.json")
            return True
        except HTTPException as exc:
            if exc.status_code == 404:
                return False
            raise


@router.post("/list", summary="查询当前账号可编辑的已发布站点（内部接口）")
async def list_sites(
    body: ListBody, x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    _check_internal_token(x_internal_token)
    user_id = (body.user_id or "").strip()
    if not user_id:
        return success_response(data={"error": "当前会话缺少用户身份，无法查询站点"})
    if not await run_in_threadpool(sites_enabled_for, user_id):
        return success_response(data={"error": DENIED_MESSAGE})
    from features.sites.listing import list_sites as collect

    try:
        items = await run_in_threadpool(collect, user_id, body.chat_id or "", body.limit)
    except HTTPException as exc:
        return success_response(data={"error": str(exc.detail)})
    return success_response(data={"ok": True, "items": items, "count": len(items)})


@router.post("/publish", summary="发布沙箱站点目录为托管站点（内部接口）")
async def publish(
    body: PublishBody, x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    _check_internal_token(x_internal_token)
    caller = (body.user_id or "").strip()
    if caller and not await run_in_threadpool(sites_enabled_for, caller):
        return success_response(data={"error": DENIED_MESSAGE})
    from core.foundation.harness.registry.host_runtime import (
        requires_remote_execution as bridge_enabled,
    )

    if bridge_enabled():
        from features.sites.desktop_publish import forward_local_site_tool

        return success_response(
            data=await forward_local_site_tool(
                "publish_site",
                body.model_dump(exclude={"user_id", "chat_id"}),
                user_id=body.user_id,
                chat_id=body.chat_id,
            )
        )

    from core.agent.tools.sandbox.session import resolve_sandbox_session
    from core.foundation.db.engine import SessionLocal
    from core.foundation.db.models import Project
    from core.foundation.infra.exceptions import AppException
    from core.workspace.projects.source import ProjectSourceService
    from core.workspace.sandbox.path_rules.containment import containment_error
    from core.workspace.sandbox.path_rules.resolution import to_physical_path
    from features.sites.service import SiteService, site_publish_payload

    user_id = caller
    if not user_id:
        return success_response(data={"error": "当前会话缺少用户身份，无法发布站点"})

    project_id, project_dir = await run_in_threadpool(
        resolve_project_context, body.chat_id or "", user_id
    )
    src = (body.src_dir or "").strip().rstrip("/")
    if not src or src == ".":
        src = project_dir if project_id else "/workspace/site"
    src = await run_in_threadpool(to_physical_path, src, user_id)
    if path_err := containment_error(src + "/"):
        return success_response(data={"error": path_err})

    source_dir = (body.source_dir or "").strip().rstrip("/")
    if source_dir:
        source_dir = await run_in_threadpool(to_physical_path, source_dir, user_id)
        if src_err := containment_error(source_dir + "/"):
            return success_response(data={"error": f"source_dir 非法: {src_err}"})
        if source_dir == src:
            return success_response(
                data={
                    "error": (
                        "src_dir 与 source_dir 不能是同一个目录：src_dir 必须指向构建产物"
                        "（先 npm run build，产物在 /workspace/.site-dist/ 下，见 init 脚本输出），"
                        "source_dir 指向源码工程目录。请构建后带两个不同的目录重试。"
                    )
                }
            )

    target_site_id = (body.site_id or "").strip()
    if not target_site_id and project_id:
        target_site_id = await run_in_threadpool(_resolve_target_site_id, project_id, user_id)
    _sess = resolve_sandbox_session(None, body.chat_id or None)
    team_source_excludes = frozenset(
        SITE_SOURCE_EXCLUDES + (BUILD_SOURCE_EXCLUDES if source_dir else ())
    )

    def load_team_source() -> tuple[Optional[List[Tuple[str, bytes]]], str]:
        team_source, team_source_root = None, ""
        with SessionLocal() as access_db:
            if target_site_id:
                target = SiteService(access_db).get_owned(target_site_id, user_id, required="edit")
                target_project = (
                    access_db.get(Project, target.project_id) if target.project_id else None
                )
                if (project_id and target.project_id != project_id) or (
                    target_project
                    and target_project.kind == "team"
                    and target.project_id != project_id
                ):
                    raise HTTPException(409, "目标站点与当前源码项目不一致，请使用该项目的会话发布")
            project = access_db.get(Project, project_id) if project_id else None
            if project and project.kind == "team":
                if source_dir:
                    if ".." in source_dir.split("/") or not (
                        source_dir == project_dir or source_dir.startswith(project_dir + "/")
                    ):
                        raise HTTPException(409, "团队站点的 source_dir 必须位于当前项目内")
                    team_source_root = source_dir[len(project_dir) :].lstrip("/")
                elif src != project_dir:
                    raise HTTPException(
                        409, "团队站点请从项目源码发布；构建产物需同时指定项目 source_dir"
                    )
                team_source = ProjectSourceService(access_db).snapshot(
                    project_id,
                    user_id,
                    relative_root=team_source_root,
                    exclude_patterns=team_source_excludes,
                )
        return team_source, team_source_root

    team_source, team_source_root = await run_in_threadpool(load_team_source)
    if team_source is not None and not source_dir:
        files, err, src_files, src_err = team_source, None, None, None
    elif source_dir:
        (files, err), (src_files, src_err) = await asyncio.gather(
            pack_and_fetch_dir(src, _sess, user_id),
            pack_and_fetch_dir(source_dir, _sess, user_id, extra_excludes=BUILD_SOURCE_EXCLUDES),
        )
    else:
        files, err = await pack_and_fetch_dir(src, _sess, user_id)
        src_files, src_err = None, None

    if source_dir and (src_err or not src_files):
        return success_response(data={"error": f"源码打包失败，站点未发布：{src_err or '空目录'}"})
    if team_source is not None and source_dir and dict(src_files) != dict(team_source):
        raise HTTPException(409, "工作副本与团队源码不一致，请先通过 Bash 保存修改后重新构建")
    if err:
        return success_response(data={"error": f"站点{err}"})
    assert files is not None
    if not source_dir and SiteService.looks_like_source_tree(p for p, _ in files):
        return success_response(
            data={
                "error": (
                    f"目录 {src} 是一个未构建的源码工程（含 package.json/src/），不能直接发布。"
                    "请先在工程目录 npm run build，再调用 publish_site(src_dir='<构建产物目录>', source_dir='<源码工程目录>')。"
                )
            }
        )

    def persist_site(files: List[Tuple[str, bytes]]) -> dict:
        db, mirrored_before = SessionLocal(), False
        try:
            if (
                project_id
                and team_source is None
                and (source_dir or not _project_root_has_package_json(project_id, user_id))
            ):
                _mirror_files_to_project_folder(
                    project_id, user_id, src_files if source_dir else files
                )
                mirrored_before = True
            if team_source is not None:
                source_service = ProjectSourceService(db)
                source_service.authorized_project(project_id, user_id, write=True)
                if dict(
                    source_service.snapshot(
                        project_id,
                        user_id,
                        lock=True,
                        relative_root=team_source_root,
                        exclude_patterns=team_source_excludes,
                    )
                ) != dict(team_source):
                    raise HTTPException(409, "发布期间团队源码已更新，请重新构建并发布")
            site = SiteService(db).publish(
                user_id=user_id,
                files=files,
                title=body.title,
                slug=body.slug,
                site_id=target_site_id,
                project_id=project_id,
                chat_id=body.chat_id or None,
                visibility=body.visibility,
                description=body.description,
                scope_id=site_scope_ref(body),
                build_info=(
                    {"kind": "build", "published_from": src, "source_dir": source_dir}
                    if source_dir
                    else None
                ),
            )
            if source_dir:
                files.clear()
            effective_project_id = _ensure_project_for_site(site.site_id, user_id, site.title)
            _bind_chat_to_project(body.chat_id or "", effective_project_id or "", user_id)
            mirrored_from, mirror_note = "", ""
            if effective_project_id:
                if team_source is not None:
                    mirrored_from = project_dir
                elif mirrored_before:
                    mirrored_from = source_dir or src
                elif source_dir:
                    if src_files:
                        _mirror_files_to_project_folder(effective_project_id, user_id, src_files)
                        mirrored_from = source_dir
                    else:
                        mirror_note = f"（注意：源码目录打包失败，未镜像进项目：{src_err}）"
                        logger.warning("[internal-sites] source mirror failed: %s", src_err)
                elif _project_root_has_package_json(effective_project_id, user_id):
                    mirror_note = (
                        "（本次发布内容未镜像回项目：项目是构建型源码工程。"
                        "下次发布请带 source_dir 参数指向源码目录，源码才会同步进项目。）"
                    )
                else:
                    _mirror_files_to_project_folder(effective_project_id, user_id, files)
                    mirrored_from = src
            return success_response(
                data=site_publish_payload(
                    site,
                    packed_dir=src,
                    mirrored_from=mirrored_from,
                    note=(
                        f"站点已发布（打包目录：{src}，请确认这正是你改动的那份代码所在目录）。"
                        "请把访问地址（url 字段，站内相对链接，形如 /site/<slug>/）以 markdown 链接形式告诉用户；"
                        "用户也可在侧边栏「站点」里管理它，或点站点卡片上的「编辑」按钮，通过对话继续修改这个站点。"
                        f"后续要在本会话里继续改这个站点：改完文件后再调 publish_site 并带 site_id='{site.site_id}'。"
                        + mirror_note
                    ),
                )
            )
        except HTTPException:
            raise
        except AppException as exc:
            return success_response(data={"error": exc.message})
        except Exception as exc:  # noqa: BLE001
            logger.exception("internal site publish failed")
            return success_response(data={"error": f"发布站点失败: {exc}"})
        finally:
            db.close()

    return await run_in_threadpool(persist_site, files)

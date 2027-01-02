"""Admin prompt management API routes (system prompt parts & multi-kind version pool)."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from api.deps import require_system_settings as require_config
from core.agent.prompt_pool import kinds as prompt_kinds_module
from core.agent.prompt_pool import storage as prompt_storage_module
from core.agent.prompt_pool import versions as prompt_versions_module
from core.foundation.auth.backend import UserContext, require_auth
from core.foundation.db.engine import get_db
from core.foundation.db.threads import run_in_session
from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Depends, HTTPException
from prompts.preview import (
    load_filesystem_parts,
    preview_desktop_version,
    runtime_preview,
    static_preview,
)
from prompts.provider import _FILE_CONTENT_CACHE
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/admin/prompts", tags=["Admin Prompts"])
logger = logging.getLogger(__name__)

CONSOLE_TOKEN_EDITOR = "控制台令牌"


async def prompt_editor(
    granted: str = Depends(require_config),
    user: Optional[UserContext] = Depends(require_auth(False)),
) -> str:
    """Authorize like ``require_config`` and name who is saving."""
    if user is not None and granted == user.user_id:
        return (user.username or user.user_id)[:64]
    return CONSOLE_TOKEN_EDITOR


def _invalidate_prompt_cache():
    from prompts.prompt_runtime import invalidate_prompt_cache

    invalidate_prompt_cache()
    _FILE_CONTENT_CACHE.clear()


def _part_id(part: Dict[str, Any]) -> str:
    return (part.get("part_id") or "").strip()


def _serialize_part(p: Dict[str, Any], *, fallback_id: str = "", extra: Dict[str, Any] | None = None) -> Dict[str, Any]:
    pid = p.get("part_id") or fallback_id
    return {
        "part_id": p.get("part_id"),
        "content": p.get("content") or "",
        "display_name": p.get("display_name") or (pid or "").split("/")[-1],
        "sort_order": int(p.get("sort_order") or 0),
        "is_enabled": bool(p.get("is_enabled", True)),
        **(extra or {}),
    }


def _sorted_active_parts(db: Session) -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
    active = _active_system_version(db) or {}
    return active, sorted(active.get("parts") or [], key=lambda x: x.get("sort_order") or 0)


def _active_system_version(db: Session) -> Optional[Dict[str, Any]]:
    return prompt_versions_module.get_active_version("system", db=db)


def _require_active_system_version(db: Session) -> Dict[str, Any]:
    active = _active_system_version(db)
    if not active:
        prompt_versions_module.seed_from_filesystem(db=db)
        active = _active_system_version(db)
    if not active:
        raise HTTPException(status_code=500, detail="no active system prompt version configured")
    return active


def _busy() -> HTTPException:
    return HTTPException(status_code=503, detail="提示词正在被频繁修改，请稍后重试")


def _edit_active_system_parts(
    db: Session,
    editor: str,
    mutate: Callable[[List[Dict[str, Any]]], Optional[List[Dict[str, Any]]]],
) -> Dict[str, Any]:
    active = _require_active_system_version(db)

    def normalized(parts: List[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
        new_parts = mutate(parts)
        return None if new_parts is None else prompt_versions_module.normalize_parts(new_parts)

    try:
        saved = prompt_versions_module.mutate_version_parts(
            "system", active["id"], normalized, db=db, updated_by=editor
        )
    except prompt_storage_module.PromptVersionConflict as exc:
        raise _busy() from exc
    if saved is None:
        raise HTTPException(status_code=404, detail="active system prompt version was deleted")
    _invalidate_prompt_cache()
    return saved


def _version_not_found(kind: str, version_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"version not found: {kind}/{version_id}")


class PartUpsertRequest(BaseModel):
    content: str = Field(..., description="Markdown content")
    display_name: str = Field(..., description="Display name")
    sort_order: int = Field(0, description="Sort order")
    is_enabled: bool = Field(True, description="Enabled flag")


class OrderUpdateRequest(BaseModel):
    order: List[Dict[str, Any]] = Field(..., description="List of {part_id, sort_order}")


class PromptImportRequest(BaseModel):
    parts: List[Dict[str, Any]] = Field(..., description="Array of prompt part objects to import")
    overwrite: bool = Field(True, description="Overwrite existing parts")


class PromptPartPayload(BaseModel):
    part_id: str
    display_name: Optional[str] = None
    content: str = ""
    sort_order: int = 0
    is_enabled: bool = True


class VersionBase(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    parts: List[PromptPartPayload] = Field(default_factory=list)


class VersionUpsertRequest(BaseModel):
    id: Optional[str] = Field(None, description="Version id within the kind (required on create)")
    kind: str = Field(..., description="system | code_exec | distillation | plan_mode | subagents | turbo")
    name: Optional[str] = None
    description: Optional[str] = None
    parts: Optional[List[PromptPartPayload]] = None
    from_id: Optional[str] = Field(None, description="Clone source version id within the same kind")
    revision: Optional[int] = Field(None, description="Revision the editor loaded (update only); enables merging")
    base: Optional[VersionBase] = Field(None, description="The version as the editor loaded it (update only).")


class KindCreateRequest(BaseModel):
    key: str = Field(..., description="标识，只用英文小写/数字/-/_；会被归一", max_length=64)
    label: str = Field("", description="显示名（tab 上的字）", max_length=60)


class DesktopPreviewRequest(BaseModel):
    version_id: str
    parts: Optional[List[PromptPartPayload]] = None


@router.get("/parts", dependencies=[Depends(require_config)], summary="提示词分段列表")
def list_parts(db: Session = Depends(get_db)):
    active, parts = _sorted_active_parts(db)
    extra = {"source": "database", "updated_at": active.get("updated_at"), "created_by": None}
    return success_response(data=[_serialize_part(p, extra=extra) for p in parts])


@router.get("/active", dependencies=[Depends(require_config)], summary="激活版本概览")
def get_active_info(db: Session = Depends(get_db)):
    result = {}
    for kind, vid in prompt_storage_module.active_map(db).items():
        v = (prompt_versions_module.get_version(kind, vid, db=db) if vid else None) or {}
        result[kind] = {
            "id": vid, "name": v.get("name"),
            "parts_count": len(v.get("parts") or []), "updated_at": v.get("updated_at"),
        }
    return success_response(data=result)


@router.get("/export", dependencies=[Depends(require_config)], summary="导出提示词分段")
def export_prompts(db: Session = Depends(get_db)):
    _, parts = _sorted_active_parts(db)
    return success_response(data=[_serialize_part(p) for p in parts])


@router.post("/import", dependencies=[Depends(require_config)], summary="导入提示词分段")
def import_prompts(
    req: PromptImportRequest, db: Session = Depends(get_db), editor: str = Depends(prompt_editor),
):
    counts = {"created": 0, "updated": 0}

    def apply(parts: List[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
        counts.update(created=0, updated=0)
        by_id = {_part_id(p): idx for idx, p in enumerate(parts)}
        for item in req.parts:
            pid = (item.get("part_id") or "").strip()
            if not pid:
                continue
            new_part = {
                "part_id": pid, "content": item.get("content", ""),
                "display_name": item.get("display_name", pid.split("/")[-1]),
                "sort_order": int(item.get("sort_order") or 0), "is_enabled": bool(item.get("is_enabled", True)),
            }
            if pid in by_id:
                if not req.overwrite:
                    continue
                parts[by_id[pid]] = new_part
                counts["updated"] += 1
            else:
                parts.append(new_part)
                by_id[pid] = len(parts) - 1
                counts["created"] += 1
        return parts if counts["created"] or counts["updated"] else None

    saved = _edit_active_system_parts(db, editor, apply)
    logger.info("admin_prompts_imported (active=%s): created=%d updated=%d", saved.get("id"), counts["created"], counts["updated"])
    return success_response(data={**counts, "message": "Import complete"})


@router.get("/parts/{part_id:path}", dependencies=[Depends(require_config)], summary="提示词分段详情")
def get_part(part_id: str, db: Session = Depends(get_db)):
    active = _active_system_version(db) or {}
    found = next((p for p in (active.get("parts") or []) if _part_id(p) == part_id), None)
    fs_data = load_filesystem_parts().get(part_id)
    if not found and not fs_data:
        raise HTTPException(status_code=404, detail=f"Part not found: {part_id}")
    return success_response(data={
        "current": _serialize_part(found or fs_data, fallback_id=part_id, extra={"source": "database" if found else "file"}),
        "filesystem_content": fs_data["content"] if fs_data else None,
    })


@router.put("/parts/{part_id:path}", dependencies=[Depends(require_config)], summary="保存提示词分段")
def upsert_part(
    part_id: str, req: PartUpsertRequest,
    db: Session = Depends(get_db), editor: str = Depends(prompt_editor),
):
    new_part = {
        "part_id": part_id, "content": req.content, "display_name": req.display_name,
        "sort_order": int(req.sort_order), "is_enabled": bool(req.is_enabled),
    }

    def apply(parts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        found_idx = next((i for i, p in enumerate(parts) if _part_id(p) == part_id), None)
        if found_idx is None:
            parts.append(dict(new_part))
        else:
            parts[found_idx] = dict(new_part)
        return parts

    saved = _edit_active_system_parts(db, editor, apply)
    logger.info("admin_prompt_part_upserted (active=%s): %s", saved.get("id"), part_id)
    return success_response(data={"part_id": part_id, "message": "Part saved"})


@router.delete("/parts/{part_id:path}", dependencies=[Depends(require_config)], summary="删除提示词分段")
def delete_part(part_id: str, db: Session = Depends(get_db), editor: str = Depends(prompt_editor)):
    removed = {"found": False}

    def apply(parts: List[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
        kept = [p for p in parts if _part_id(p) != part_id]
        removed["found"] = len(kept) != len(parts)
        return kept if removed["found"] else None

    saved = _edit_active_system_parts(db, editor, apply)
    if not removed["found"]:
        raise HTTPException(status_code=404, detail=f"Part not found in active version: {part_id}")
    logger.info("admin_prompt_part_deleted (active=%s): %s", saved.get("id"), part_id)
    return success_response(data={"part_id": part_id, "message": "Part removed from active version"})


@router.put("/order", dependencies=[Depends(require_config)], summary="提示词分段排序")
def update_order(
    req: OrderUpdateRequest, db: Session = Depends(get_db), editor: str = Depends(prompt_editor),
):
    order_map = {
        str(item["part_id"]): int(item["sort_order"])
        for item in req.order if item.get("part_id") and item.get("sort_order") is not None
    }
    if not order_map:
        return success_response(data={"message": "No order changes"})

    def apply(parts: List[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
        changed = False
        for p in parts:
            pid = _part_id(p)
            if pid in order_map and p.get("sort_order") != order_map[pid]:
                p["sort_order"] = order_map[pid]
                changed = True
        return parts if changed else None

    saved = _edit_active_system_parts(db, editor, apply)
    logger.info("admin_prompt_order_updated (active=%s): %d items", saved.get("id"), len(order_map))
    return success_response(data={"message": "Order updated"})


@router.post("/preview", dependencies=[Depends(require_config)], summary="预览运行时提示词")
async def preview_prompt():
    runtime = await runtime_preview()
    return success_response(data=runtime if runtime else await run_in_session(static_preview))


@router.get("/kinds", dependencies=[Depends(require_config)], summary="提示词 kind（tab）清单")
def list_prompt_kinds(db: Session = Depends(get_db)):
    return success_response(data={"kinds": prompt_kinds_module.all_kinds(db)})


@router.post("/kinds", dependencies=[Depends(require_config)], summary="新建提示词 tab")
def create_prompt_kind(
    req: KindCreateRequest, db: Session = Depends(get_db), editor: str = Depends(prompt_editor),
):
    try:
        created = prompt_kinds_module.create_custom_kind(req.key, req.label, db=db, updated_by=editor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return success_response(data=created)


@router.delete("/kinds/{key}", dependencies=[Depends(require_config)], summary="删除提示词 tab")
def delete_prompt_kind(key: str, db: Session = Depends(get_db)):
    try:
        ok = prompt_kinds_module.delete_custom_kind(key, db=db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not ok:
        raise HTTPException(status_code=404, detail=f"kind not found: {key}")
    return success_response(data={"deleted": key})


@router.get("/versions", dependencies=[Depends(require_config)], summary="版本池列表")
def list_pool_versions(kind: Optional[str] = None, db: Session = Depends(get_db)):
    return success_response(data={
        "versions": prompt_versions_module.list_versions(kind=kind, db=db),
        "active": prompt_storage_module.active_map(db),
    })


@router.get("/versions/{kind}/{version_id}", dependencies=[Depends(require_config)], summary="版本池版本详情")
def get_pool_version(kind: str, version_id: str, db: Session = Depends(get_db)):
    v = prompt_versions_module.get_version(kind, version_id, db=db)
    if v is None:
        raise _version_not_found(kind, version_id)
    return success_response(data=v)


@router.post("/versions", dependencies=[Depends(require_config)], summary="创建版本池版本")
def create_pool_version(
    req: VersionUpsertRequest, db: Session = Depends(get_db), editor: str = Depends(prompt_editor),
):
    if not req.id:
        raise HTTPException(status_code=400, detail="id is required when creating a version")
    if prompt_versions_module.get_version(req.kind, req.id, db=db) is not None:
        raise HTTPException(status_code=409, detail=f"version already exists: {req.kind}/{req.id}")
    parts = [p.model_dump() for p in req.parts] if req.parts is not None else None
    try:
        saved = prompt_versions_module.upsert_version(
            req.kind, req.id, name=req.name, description=req.description,
            parts=parts, from_id=req.from_id, db=db, updated_by=editor,
        )
    except prompt_storage_module.PromptVersionExists:
        raise HTTPException(status_code=409, detail=f"version already exists: {req.kind}/{req.id}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return success_response(data=saved)


@router.put("/versions/{kind}/{version_id}", dependencies=[Depends(require_config)], summary="更新版本池版本")
def update_pool_version(
    kind: str, version_id: str, req: VersionUpsertRequest,
    db: Session = Depends(get_db), editor: str = Depends(prompt_editor),
):
    if req.revision is None and prompt_versions_module.get_version(kind, version_id, db=db) is None:
        raise _version_not_found(kind, version_id)
    parts = [p.model_dump() for p in req.parts] if req.parts is not None else None
    base = req.base.model_dump() if req.base is not None else None
    try:
        report = prompt_versions_module.save_version(
            kind, version_id, name=req.name, description=req.description,
            parts=parts, base=base, base_revision=req.revision, db=db, updated_by=editor,
        )
    except KeyError:
        raise _version_not_found(kind, version_id)
    except prompt_storage_module.PromptVersionConflict as exc:
        raise _busy() from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    saved = {
        **report["version"],
        "is_active": prompt_storage_module.active_map(db).get(kind) == version_id,
        "merge": {k: report[k] for k in ("merged", "merged_with", "conflicts", "conflict_copy", "recreated")},
    }
    return success_response(data=saved)


@router.delete("/versions/{kind}/{version_id}", dependencies=[Depends(require_config)], summary="删除版本池版本")
def delete_pool_version(kind: str, version_id: str, db: Session = Depends(get_db)):
    try:
        prompt_versions_module.delete_version(kind, version_id, db=db)
    except KeyError:
        raise _version_not_found(kind, version_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return success_response(data={"kind": kind, "id": version_id, "message": "deleted"})


@router.post("/versions/{kind}/{version_id}/activate", dependencies=[Depends(require_config)], summary="激活版本池版本")
def activate_pool_version(
    kind: str, version_id: str, db: Session = Depends(get_db), editor: str = Depends(prompt_editor),
):
    try:
        prompt_versions_module.activate_version(kind, version_id, db=db, updated_by=editor)
    except KeyError:
        raise _version_not_found(kind, version_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    _invalidate_prompt_cache()
    logger.info("prompt_version_activated: %s/%s", kind, version_id)
    return success_response(data={"kind": kind, "id": version_id, "message": "activated"})


@router.post("/versions/seed", dependencies=[Depends(require_config)], summary="初始化版本池")
def seed_pool(db: Session = Depends(get_db)):
    result = prompt_versions_module.seed_from_filesystem(db=db)
    _invalidate_prompt_cache()
    return success_response(data=result)


@router.post("/desktop-preview")
async def desktop_preview(request: DesktopPreviewRequest, _=Depends(require_config)):
    """Render a saved desktop version without activating it or launching an agent."""
    version = await run_in_session(
        lambda db: prompt_versions_module.get_version("desktop", request.version_id, db=db)
    )
    if version is None:
        raise HTTPException(404, "desktop prompt version not found")
    if request.parts is not None:
        version = {**version, "parts": [p.model_dump() for p in request.parts]}
    return success_response(await preview_desktop_version(version))


@router.get("/snapshot", dependencies=[Depends(require_config)])
def export_snapshot(db: Session = Depends(get_db)):
    from core.workspace.site_content.snapshots import build_prompt_snapshot
    return success_response(build_prompt_snapshot(db))


@router.post("/snapshot", dependencies=[Depends(require_config)])
def import_snapshot(
    body: Dict[str, Any], db: Session = Depends(get_db), editor: str = Depends(prompt_editor),
):
    from core.workspace.site_content.snapshots import ContentSnapshotError, import_prompt_snapshot

    try:
        result = import_prompt_snapshot(db, body, overwrite=True, default_updated_by=editor)
    except ContentSnapshotError as exc:
        raise HTTPException(400, str(exc)) from exc
    _invalidate_prompt_cache()
    return success_response(result)

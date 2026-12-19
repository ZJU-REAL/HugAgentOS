"""Admin prompt management API routes (system prompt parts & multi-kind version pool)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from api.deps import require_system_settings as require_config
from core.auth.backend import UserContext, require_auth
from core.config.store.execution_options import code_capability_enabled
from core.db.engine import get_db
from core.db.threads import run_in_session
from core.infra.responses import success_response
from core.llm import (
    prompt_kinds as prompt_kinds_module,
    prompt_rendering as prompt_rendering_module,
    prompt_storage as prompt_storage_module,
    prompt_versions as prompt_versions_module,
)
from fastapi import APIRouter, Depends, HTTPException
from prompts.prompt_config import load_prompt_config
from prompts.provider import _FILE_CONTENT_CACHE, FilesystemPromptProvider
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/admin/prompts", tags=["Admin Prompts"])
logger = logging.getLogger(__name__)

CONSOLE_TOKEN_EDITOR = "控制台令牌"


# ── Helpers ─────────────────────────────────────────────────────────────────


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


def _resolve_prompt_dir() -> Path:
    from prompts.prompt_runtime import _resolve_prompt_dir

    raw = getattr(load_prompt_config().system_prompt, "prompt_dir", None) or "./prompts/prompt_text/default"
    return _resolve_prompt_dir(raw)


def _part_id(part: Dict[str, Any]) -> str:
    return (part.get("part_id") or "").strip()


def _serialize_part(p: Dict[str, Any], *, fallback_id: str = "", extra: Dict[str, Any] | None = None) -> Dict[str, Any]:
    pid = p.get("part_id") or fallback_id
    out = {
        "part_id": p.get("part_id"),
        "content": p.get("content") or "",
        "display_name": p.get("display_name") or (pid or "").split("/")[-1],
        "sort_order": int(p.get("sort_order") or 0),
        "is_enabled": bool(p.get("is_enabled", True)),
    }
    if extra:
        out.update(extra)
    return out


def _sorted_active_parts(db: Session) -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
    active = _active_system_version(db) or {}
    return active, sorted(active.get("parts") or [], key=lambda x: x.get("sort_order") or 0)


def _load_fs_parts() -> Dict[str, Dict[str, Any]]:
    config = load_prompt_config()
    provider = FilesystemPromptProvider(prompt_dir=_resolve_prompt_dir(), strict_vars=False)
    fs_parts: Dict[str, Dict[str, Any]] = {}
    for idx, raw_id in enumerate(config.system_prompt.parts or []):
        part_id = raw_id.strip()
        if not part_id:
            continue
        fs_parts[part_id] = {
            "part_id": part_id,
            "content": provider.get_prompt(part_id, "system", vars={}),
            "display_name": part_id.split("/")[-1] if "/" in part_id else part_id,
            "sort_order": idx * 10,
            "is_enabled": True,
            "source": "file",
        }
    return fs_parts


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


# ── Request schemas ─────────────────────────────────────────────────────────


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


# ── Preview helpers ─────────────────────────────────────────────────────────


def _tool_name_from_schema(schema: Dict[str, Any]) -> str:
    func = schema.get("function") if isinstance(schema, dict) else None
    return str(func.get("name") or "") if isinstance(func, dict) else ""


def _render_tool_schema_appendix(tool_schemas: List[Dict[str, Any]]) -> str:
    if not tool_schemas:
        return ""
    lines = [
        "## 运行时工具描述（tool schemas）", "",
        "以下工具描述由模型的工具 schema 通道注入，不是 system prompt 文本；后台预览将其展开，便于审计完整运行时上下文。",
    ]
    for schema in tool_schemas:
        func = schema.get("function") if isinstance(schema, dict) else None
        name = str(func.get("name") or "").strip() if isinstance(func, dict) else ""
        if not name:
            continue
        desc = str(func.get("description") or "").strip()
        props = (func.get("parameters") or {}).get("properties") if isinstance(func.get("parameters"), dict) else None
        param_names = [str(k) for k in props.keys()] if isinstance(props, dict) else []
        lines.extend(["", f"### {name}"])
        if desc:
            lines.append(desc)
        if param_names:
            lines.append("参数：" + ", ".join(f"`{p}`" for p in param_names))
    return "\n".join(lines).strip()


def _active_prompt_versions(db: Session):
    active = prompt_versions_module.get_active_version("system", db=db)
    code_active = prompt_versions_module.get_active_version("code_exec", db=db)
    code_seg = prompt_rendering_module.render_kind_segment("code_exec", db) if code_capability_enabled() else ""
    return active, code_active, code_seg


async def _runtime_prompt_preview(*, approval_mode: Optional[str] = None) -> Optional[Dict[str, Any]]:
    clients: List[Any] = []
    try:
        from core.llm.factory import create_agent_executor

        agent, clients = await create_agent_executor(
            current_user_id="admin_preview", chat_id="admin_prompt_preview", approval_mode=approval_mode,
        )
        toolkit = getattr(agent, "toolkit", None)
        tool_schemas = toolkit.get_json_schemas() if toolkit else []
        skill_prompt = (toolkit.get_agent_skill_prompt() or "") if toolkit and hasattr(toolkit, "get_agent_skill_prompt") else ""
        system_prompt = (
            getattr(agent, "_jx_compaction_system_prompt", None)
            or getattr(agent, "sys_prompt", None)
            or getattr(agent, "_sys_prompt", None)
            or ""
        )
        if not system_prompt:
            return None
        tool_appendix = _render_tool_schema_appendix(tool_schemas)
        audit_prompt = (
            system_prompt + "\n\n<!-- ↓↓↓ 工具描述由 tool schemas 注入；以下为后台审计展开 ↓↓↓ -->\n\n" + tool_appendix
            if tool_appendix else system_prompt
        )
        active, code_active, code_seg = await run_in_session(_active_prompt_versions)
        enabled_parts = sum(
            1 for p in ((active.get("parts") if active else []) or [])
            if p.get("is_enabled", True) and (p.get("content") or "").strip()
        )
        return {
            "prompt": audit_prompt, "system_prompt": system_prompt,
            "part_count": enabled_parts + bool(code_seg) + bool(skill_prompt) + bool(tool_appendix),
            "char_count": len(audit_prompt), "system_prompt_char_count": len(system_prompt),
            "skill_prompt_char_count": len(skill_prompt), "tool_schema_char_count": len(tool_appendix),
            "active_version": f"{active['kind']}/{active['id']}" if active else None,
            "code_capability_active_version": f"{code_active['kind']}/{code_active['id']}" if code_active else None,
            "code_capability_appended": bool(code_seg), "skill_prompt_appended": bool(skill_prompt),
            "tool_schema_appended": bool(tool_appendix), "tool_schema_count": len(tool_schemas),
            "tool_names": [n for s in tool_schemas if (n := _tool_name_from_schema(s))],
            "tool_schemas": tool_schemas, "preview_mode": "runtime",
        }
    except Exception as exc:
        logger.warning("runtime prompt preview failed; using static fallback: %s", exc)
        return None
    finally:
        if clients:
            try:
                from core.llm.mcp.manager import close_clients
                await close_clients(clients)
            except Exception as exc:
                logger.warning("runtime prompt preview client cleanup failed: %s", exc)


def _static_prompt_preview(db: Session) -> Dict[str, Any]:
    active = prompt_versions_module.get_active_version("system", db=db)
    if active and active.get("parts"):
        raw_parts = active["parts"]
        base: Dict[str, Any] = {"active_version": f"{active['kind']}/{active['id']}"}
    else:
        raw_parts = list(_load_fs_parts().values())
        base = {}
    chunks = [(p.get("content") or "").strip() for p in raw_parts if p.get("is_enabled", True) and (p.get("content") or "").strip()]
    prompt, part_count = "\n\n".join(chunks), len(chunks)
    seg = ""
    if code_capability_enabled():
        try:
            seg = prompt_rendering_module.render_kind_segment("code_exec", db) or ""
        except Exception:
            seg = ""
    if seg:
        prompt += (
            "\n\n<!-- ↓↓↓ 代码执行能力段（CODE_CAPABILITY_ENABLED 全模式"
            "注入，运行时由 agent_factory 追加；编辑请到「代码执行」提示词版本池）"
            " ↓↓↓ -->\n\n" + seg
        )
        part_count += 1
    base.update({
        "prompt": prompt, "system_prompt": prompt, "part_count": part_count, "char_count": len(prompt),
        "code_capability_appended": bool(seg), "skill_prompt_appended": False, "tool_schema_appended": False,
        "tool_schema_count": 0, "tool_names": [], "tool_schemas": [], "preview_mode": "static_fallback",
    })
    return base


# ── System part routes ──────────────────────────────────────────────────────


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
    fs_data = _load_fs_parts().get(part_id)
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
    runtime = await _runtime_prompt_preview()
    return success_response(data=runtime if runtime else await run_in_session(_static_prompt_preview))


# ── Version pool routes (row-backed, multi-kind) ───────────────────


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
    parts = [p.model_dump() for p in (req.parts or [])] if req.parts is not None else None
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
    parts = [p.model_dump() for p in (req.parts or [])] if req.parts is not None else None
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
    from core.config.local_mode import local_mode_enabled
    from core.sandbox.workspace.desktop import workspace_directory
    from core.sandbox.workspace.paths import WORKSPACE
    from prompts.constants import SKIP_PARTS
    from prompts.desktop_templates import desktop_version, render_desktop_part
    from prompts.prompt_runtime import build_system_prompt

    version = await run_in_session(
        lambda db: prompt_versions_module.get_version("desktop", request.version_id, db=db)
    )
    if version is None:
        raise HTTPException(404, "desktop prompt version not found")
    if request.parts is not None:
        version = {**version, "parts": [p.model_dump() for p in request.parts]}
    local = local_mode_enabled()
    ctx = {"chat_id": "admin_prompt_preview", "approval_mode": "ask"}
    with desktop_version(version):
        if not local:
            ctx["preview_environment"] = render_desktop_part("environment", environment_xml=(
                "<environment_context>\n  <cwd>{runtime.cwd}</cwd>\n"
                "  <os>{runtime.os}</os>\n  <os_release>{runtime.os_release}</os_release>\n"
                "  <architecture>{runtime.architecture}</architecture>\n"
                "  <shell>{runtime.shell}</shell>\n  <shell_executable>{runtime.shell_executable}</shell_executable>\n"
                "  <current_date>{runtime.current_date}</current_date>\n  <timezone>{runtime.timezone}</timezone>\n"
                "  <filesystem>{runtime.filesystem}</filesystem>\n</environment_context>"
            )) or " "
        prompt = build_system_prompt(load_prompt_config(), ctx, desktop_preview=True)
        if code_capability_enabled():
            parts = await run_in_session(lambda db: prompt_rendering_module.effective_parts("code_exec", db=db))
            prompt += "\n\n" + "\n\n".join(
                p["content"] for p in sorted(parts, key=lambda p: p.get("sort_order", 0))
                if p.get("is_enabled", True) and p.get("part_id") not in SKIP_PARTS["code_exec"]
            )
        tool = render_desktop_part("bash_tool", cwd=workspace_directory(WORKSPACE, ctx["chat_id"]) if local else "{runtime.cwd}")
        runtime = await _runtime_prompt_preview(approval_mode="ask") if local else None
        if runtime:
            prompt = runtime["prompt"]
        conditional = {
            p["part_id"]: p.get("content", "") for p in version.get("parts", [])
            if p.get("is_enabled", True) and p["part_id"] not in {"environment", "guidance", "bash_tool"}
        }
    return success_response({
        "prompt": prompt, "bash_tool": tool, "conditional_parts": conditional,
        "environment_source": "local_host" if local else "runtime_placeholders",
        "version_id": version["id"], "preview_mode": "runtime" if runtime else "template",
    })


@router.get("/snapshot", dependencies=[Depends(require_config)])
def export_snapshot(db: Session = Depends(get_db)):
    from core.files.content.content_blocks import build_prompt_snapshot
    return success_response(build_prompt_snapshot(db))


@router.post("/snapshot", dependencies=[Depends(require_config)])
def import_snapshot(
    body: Dict[str, Any], db: Session = Depends(get_db), editor: str = Depends(prompt_editor),
):
    from core.files.content.content_blocks import ContentSnapshotError, import_prompt_snapshot

    try:
        result = import_prompt_snapshot(db, body, overwrite=True, default_updated_by=editor)
    except ContentSnapshotError as exc:
        raise HTTPException(400, str(exc)) from exc
    _invalidate_prompt_cache()
    return success_response(result)

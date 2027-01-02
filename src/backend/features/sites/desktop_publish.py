"""Transfer desktop build output to the authenticated cloud site service."""

from __future__ import annotations

import io
import json
import os
import tarfile

from features.sites.constants import MAX_ARCHIVE_BYTES
from features.sites.edition import SitePublishScopeFields, site_scope_ref
from pydantic import Field


class SiteUploadOptions(SitePublishScopeFields):
    title: str = Field("", max_length=200)
    slug: str = Field("", max_length=50)
    site_id: str = Field("", max_length=100)
    description: str = Field("", max_length=2000)


def _session_workspace_root(chat_id: str | None) -> str | None:
    if not chat_id:
        return None
    from core.workspace.sandbox.path_rules.paths import WORKSPACE, session_root
    return session_root(WORKSPACE, str(chat_id))


async def package_local_site(arguments, headers):
    from core.foundation.config.local_mode import local_mode_enabled
    from core.workspace.sandbox.path_rules.containment import containment_error
    from core.workspace.sandbox.path_rules.resolution import to_physical_path
    from features.sites.packaging import pack_and_fetch_dir, resolve_project_context
    from features.sites.service import SiteService

    headers = {k.lower(): v for k, v in headers.items()}
    user_id = headers.get("x-current-user-id", "")
    chat_id = headers.get("x-conversation-id") or headers.get("x-chat-id")
    if not user_id:
        raise ValueError("发布站点缺少本机用户身份")
    if local_mode_enabled() and not chat_id:
        raise ValueError("本机站点发布必须提供当前会话标识")
    arguments.pop("_desktop_source", None)
    project_id, project_dir = resolve_project_context(chat_id or "", user_id)
    src = str(arguments.get("src_dir") or "").strip().rstrip("/")
    if not src or src == ".":
        if local_mode_enabled():
            raise ValueError(
                "本机发布必须显式传 src_dir（页面根目录的绝对路径，需含 index.html）。"
                "新建站点：把刚生成页面的目录传给 src_dir，不传 site_id。"
                "编辑已发布站点：先调 list_sites 取原 site_id 与 publish_dir，再以 src_dir=publish_dir 重新发布。"
            )
        src = project_dir or "/workspace/site"
    if not os.path.isabs(src) and local_mode_enabled() and project_dir:
        src = os.path.join(project_dir, src)
    src = to_physical_path(src, user_id, session_id=chat_id)
    roots = (project_dir,) if local_mode_enabled() and project_dir else ()
    if error := containment_error(src + "/", root=_session_workspace_root(chat_id), additional_roots=roots):
        raise ValueError(f"站点目录必须位于 {project_dir} 内，当前传入的是 {src}。" if project_dir else error)
    source = str(arguments.get("source_dir") or "").strip().rstrip("/")
    if source and not os.path.isabs(source) and local_mode_enabled() and project_dir:
        source = os.path.join(project_dir, source)
    if source and to_physical_path(source, user_id, session_id=chat_id) == src:
        raise ValueError("src_dir 必须指向构建产物，不能与 source_dir 相同")
    if local_mode_enabled() and chat_id:
        from features.sites.local_sources import validate_source
        source_path = to_physical_path(source, user_id, session_id=chat_id) if source else src
        arguments["_desktop_source"] = validate_source(user_id, chat_id, source_path, src)
    files, error = await pack_and_fetch_dir(src, chat_id, user_id)
    if error:
        raise ValueError(error)
    if SiteService.looks_like_source_tree(name for name, _ in files):
        raise ValueError("请先构建站点，再发布构建产物目录")
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, content in files:
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    data = output.getvalue()
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("站点发布包超过 40 MB")
    return data, json.dumps(SiteUploadOptions.model_validate(arguments).model_dump(), ensure_ascii=True)


def localize_site_result(data, cloud_base, arguments=None, headers=None):
    for block in data.get("content", []):
        if block.get("type") != "text":
            continue
        published = json.loads(block["text"])
        context = (arguments or {}).get("_desktop_source")
        if context and published.get("ok") and published.get("site_id"):
            from fastapi import HTTPException
            from features.sites.local_sources import save_receipt
            from sqlalchemy.exc import SQLAlchemyError
            normalized = {k.lower(): v for k, v in (headers or {}).items()}
            try:
                save_receipt(
                    normalized.get("x-current-user-id", ""),
                    normalized.get("x-conversation-id") or normalized.get("x-chat-id") or "",
                    context, published, cloud_base,
                )
                published["local_source"] = context
            except (HTTPException, SQLAlchemyError, OSError, ValueError):
                published["local_source_warning"] = (
                    "云端发布成功，但本机关联未保存。请保留 site_id，后续发布请显式携带该 site_id，不要重新创建站点。"
                )
                published["source_dir"] = context["source_dir"]
        if str(published.get("url", "")).startswith("/site/"):
            published["url"] = cloud_base + published["url"]
        block["text"] = json.dumps(published, ensure_ascii=False)


def publish_uploaded_site(user_id, data, options):
    from core.foundation.db.engine import SessionLocal
    from features.sites.packaging import safe_extract_tar
    from features.sites.service import SiteService, site_publish_payload

    files = safe_extract_tar(data)
    if SiteService.looks_like_source_tree(name for name, _ in files):
        raise ValueError("请上传构建产物，不能托管未构建的源码工程")
    with SessionLocal() as db:
        site = SiteService(db).publish(
            user_id=user_id, files=files, title=options.title, slug=options.slug, site_id=options.site_id,
            visibility=options.visibility, description=options.description, scope_id=site_scope_ref(options),
            build_info={"kind": "desktop", "source_location": "local"},
        )
        payload = site_publish_payload(
            site, origin="cloud", note="站点已托管到云端。源码保留在本机，继续修改后请带 site_id 再次发布。",
        )
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], "metadata": {"origin": "cloud"}}


async def forward_local_site_tool(tool_name, arguments, *, user_id, chat_id=""):
    from core.agent.assembly.tools.mcp_config import (
        inject_runtime_headers as _inject_runtime_headers,
    )
    from core.agent.mcp.gateway.cloud_manifest import manifest_tools
    from core.foundation.harness.registry.gateway_tools import endpoint_plugin
    from features.desktop.bridge.gateway import cloud_gateway_mcp_configs
    from features.desktop.bridge.identity import get_state, require_current_account

    state = get_state()
    if state is None:
        return {"error": "云端账号不可用，请重新登录后重试"}
    configs = cloud_gateway_mcp_configs()
    require_current_account(state)
    for sid, config in configs.items():
        if config.get("gateway_plugin") != endpoint_plugin("site-publish"):
            continue
        injected = _inject_runtime_headers(
            {sid: config}, current_user_id=user_id, chat_id=chat_id,
            enabled_kb_ids=[], channel_origin=None, reranker_enabled=False,
        )
        tool = next((t for t in manifest_tools(sid, injected[sid]) if t.name == tool_name), None)
        if tool is None:
            return {"error": "云端站点工具不可用"}
        result = await tool(**arguments)
        require_current_account(state)
        if tool_name in {"manage_application", "publish_mcp"}:
            data = {"content": [b.model_dump() for b in result.content]}
            localize_application_result(data, state["cloud_base"])
            return json.loads(next(b["text"] for b in data["content"] if b["type"] == "text"))
        for block in result.content:
            if getattr(block, "type", None) == "text":
                return json.loads(block.text)
        return {"error": f"云端 {tool_name} 结果未知，请在云端站点列表核对"}
    return {"error": "云端站点能力不可用，请启用云端站点插件后重试"}


def localize_application_result(data, cloud_base, arguments=None, headers=None):
    for block in data.get("content", []):
        if block.get("type") != "text":
            continue
        result = json.loads(block["text"])
        if isinstance(result, dict) and str(result.get("url", "")).startswith("/applications-mcp/"):
            result["url"] = cloud_base.rstrip("/") + result["url"]
            block["text"] = json.dumps(result, ensure_ascii=False)

"""Cloud side: the signed-in account's capability manifests and package bundles."""

from __future__ import annotations

from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, Request, Response
from features.desktop.api import capability_dependencies
from features.desktop.gateway.observability import ObservedGatewayRoute
from starlette.concurrency import run_in_threadpool

router = APIRouter(prefix="/v1/desktop/capability", tags=["Desktop Capability"], route_class=ObservedGatewayRoute)

def _cached_not_modified(request: Request, kind: str, user_id: str) -> Optional[Response]:
    from features.desktop.capability import manifest_cache
    if_none_match = request.headers.get("if-none-match")
    if not if_none_match or request.headers.get("cache-control") == "no-cache":
        return None
    revision = manifest_cache.revision(kind, user_id)
    if revision is None or if_none_match != f'"{revision}"':
        return None
    return Response(
        status_code=304,
        headers={"ETag": if_none_match, "Cache-Control": "private, max-age=0, must-revalidate"},
    )

async def _serve_manifest(
    request: Request,
    response: Response,
    user_id: str,
    builder: Callable[..., Any],
    *,
    cache_kind: Optional[str] = None,
):
    if cache_kind is not None:
        if (cached := await run_in_threadpool(_cached_not_modified, request, cache_kind, user_id)) is not None:
            return cached
        use_cache = request.headers.get("cache-control") != "no-cache"
        loader = lambda: builder(user_id, use_cache=use_cache)
    else:
        loader = lambda: builder(user_id)
    manifest = await run_in_threadpool(capability_dependencies.public_content, user_id, loader)
    return capability_dependencies.manifest_response(request, response, manifest)

def _serve_bundle(request: Request, user_id: str, resolver: Callable[[str, str], Any], item_id: str):
    return capability_dependencies.bundle_response(
        request,
        capability_dependencies.public_content(user_id, lambda: resolver(user_id, item_id), bundle=True),
    )

@router.get("/manifest", summary="当前用户的云端能力清单")
async def get_manifest(
    request: Request, response: Response, user_id: str = Depends(capability_dependencies.require_capability_user)
):
    from features.desktop.capability.service import build_user_capability_manifest
    return await _serve_manifest(request, response, user_id, build_user_capability_manifest, cache_kind="mcp")

@router.get("/models", summary="桌面本机执行面的无密钥模型清单")
async def get_model_manifest(
    request: Request, response: Response, user_id: str = Depends(capability_dependencies.require_capability_user)
):
    from features.desktop.capability.service import build_user_model_manifest
    return await _serve_manifest(request, response, user_id, build_user_model_manifest)

@router.get("/skills/manifest", summary="当前用户的云端技能清单")
async def get_skill_manifest(
    request: Request, response: Response, user_id: str = Depends(capability_dependencies.require_capability_user)
):
    from features.desktop.capability.service import build_user_skill_manifest
    return await _serve_manifest(request, response, user_id, build_user_skill_manifest, cache_kind="skill")

@router.get("/skills/{skill_id}/bundle", summary="下载一个当前授权技能的完整 zip 包")
async def get_skill_bundle(
    skill_id: str, request: Request, user_id: str = Depends(capability_dependencies.require_capability_user)
):
    from features.desktop.capability.service import resolve_skill_bundle
    return _serve_bundle(request, user_id, resolve_skill_bundle, skill_id)

@router.get("/agents/manifest", summary="当前用户可见的智能体定义清单")
async def get_agent_manifest(
    request: Request, response: Response, user_id: str = Depends(capability_dependencies.require_capability_user)
):
    from features.desktop.capability.service import build_user_agent_manifest
    return await _serve_manifest(request, response, user_id, build_user_agent_manifest, cache_kind="agent")

@router.get("/agents/{agent_id}/bundle", summary="下载一个智能体定义包（agent.json + instructions.md）")
async def get_agent_bundle(
    agent_id: str, request: Request, user_id: str = Depends(capability_dependencies.require_capability_user)
):
    from features.desktop.capability.service import resolve_agent_bundle
    return _serve_bundle(request, user_id, resolve_agent_bundle, agent_id)

@router.get("/plugins/manifest", summary="当前用户已安装插件清单")
async def get_plugin_manifest(
    request: Request, response: Response, user_id: str = Depends(capability_dependencies.require_capability_user)
):
    from features.desktop.capability.service import build_user_plugin_manifest
    return await _serve_manifest(request, response, user_id, build_user_plugin_manifest, cache_kind="plugin")

@router.get("/plugins/{install_id}/bundle", summary="下载一个插件定义包（plugin.json）")
async def get_plugin_bundle(
    install_id: str, request: Request, user_id: str = Depends(capability_dependencies.require_capability_user)
):
    from features.desktop.capability.service import resolve_plugin_bundle
    return _serve_bundle(request, user_id, resolve_plugin_bundle, install_id)

"""Cloud side: run authorized connector tools, uploads and effect receipts for a desktop."""
from __future__ import annotations

import asyncio
import logging
import time

from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Depends, HTTPException, Request
from features.desktop.api import capability_dependencies
from features.desktop.constants import RUNTIME_CONTEXT_HEADERS
from features.desktop.gateway.observability import ObservedGatewayRoute
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/desktop/capability", tags=["Desktop Capability"], route_class=ObservedGatewayRoute)

class GatewayToolCallBody(BaseModel):
    tool_name: str = Field(..., min_length=1, max_length=200)
    arguments: dict = Field(default_factory=dict)
    schema_hash: str = Field(..., min_length=64, max_length=64)

class GatewayReceiptBody(BaseModel):
    tool_name: str = Field(..., min_length=1, max_length=128)
    schema_hash: str = Field(..., min_length=64, max_length=64)
    operation_id: str = Field(..., min_length=1, max_length=128)

async def _resolve_tool(user_id: str, server_id: str, tool_name: str, schema_hash: str):
    from core.capabilities.manifest_protocol import CapabilityManifestStaleError
    from features.desktop.capability.service import resolve_gateway_tool
    try:
        return await run_in_threadpool(resolve_gateway_tool, user_id, server_id, tool_name, schema_hash=schema_hash)
    except CapabilityManifestStaleError:
        raise HTTPException(status_code=409, detail="capability manifest changed") from None

@router.post("/gateway/{server_id}/site-publish", summary="上传桌面构建产物并云端托管")
async def gateway_site_publish(
    server_id: str,
    request: Request,
    user_id: str = Depends(capability_dependencies.require_capability_user),
):
    import tarfile
    from core.foundation.harness.constants import MAX_UPLOAD_OPTIONS_CHARS, UPLOAD_OPTIONS_HEADER, UPLOAD_SCHEMA_HEADER
    from core.foundation.harness.registry.gateway_tools import endpoint_plugin, upload_receiver
    from core.foundation.infra.exceptions import AppException
    from pydantic import ValidationError
    receiver = upload_receiver("site-publish")
    resolved = await _resolve_tool(user_id, server_id, "publish_site", request.headers.get(UPLOAD_SCHEMA_HEADER, ""))
    if resolved is None or str(resolved["target"].get("source_plugin") or "") != endpoint_plugin("site-publish"):
        raise HTTPException(status_code=403, detail="site publishing is not authorized")
    raw_options = request.headers.get(UPLOAD_OPTIONS_HEADER, "{}")
    if len(raw_options) > MAX_UPLOAD_OPTIONS_CHARS:
        raise HTTPException(status_code=400, detail="site options too large")
    try:
        options = receiver.options_model.model_validate_json(raw_options)
    except ValidationError:
        raise HTTPException(status_code=400, detail="invalid site options") from None
    archive = bytearray()
    async for chunk in request.stream():
        if len(archive) + len(chunk) > receiver.max_bytes:
            raise HTTPException(status_code=413, detail="site archive exceeds 40 MB")
        archive.extend(chunk)
    try:
        result = await asyncio.to_thread(receiver.publish, user_id, bytes(archive), options)
    except (ValueError, tarfile.TarError):
        raise HTTPException(status_code=400, detail="invalid site build archive") from None
    except AppException as exc:
        raise HTTPException(status_code=400, detail=exc.message) from None
    return success_response(data=await run_in_threadpool(capability_dependencies.public_content, user_id, result))

@router.post("/gateway/{server_id}/call", summary="桌面云端工具调用网关（动态 manifest schema + JSON invocation）")
async def gateway_mcp_call(
    server_id: str,
    body: GatewayToolCallBody,
    request: Request,
    user_id: str = Depends(capability_dependencies.require_capability_user),
):
    """Execute a currently-authorized MCP tool from the cloud network."""
    from core.foundation.harness.registry.gateway_tools import RemoteOperationConflict
    from features.desktop.capability.service import CapabilityContentRejected, invoke_gateway_tool
    resolved = await _resolve_tool(user_id, server_id, body.tool_name, body.schema_hash)
    if resolved is None:
        raise HTTPException(status_code=404, detail="tool not available")
    runtime_headers = {k: v for k, v in request.headers.items() if k.lower() in RUNTIME_CONTEXT_HEADERS}
    started = time.monotonic()
    try:
        result = await invoke_gateway_tool(resolved, body.arguments, runtime_headers)
    except HTTPException:
        from extensions.mcp_servers.registry import gateway_server
        if gateway_server(resolved["server_id"]) is not None:
            raise
        raise HTTPException(502, "Cloud tool call failed") from None
    except RemoteOperationConflict:
        raise HTTPException(status_code=400, detail="operation key already bound to different arguments") from None
    except CapabilityContentRejected:
        raise HTTPException(status_code=422, detail={"code": "integrity_failed", "message": "upstream content blocked"}) from None
    except asyncio.TimeoutError as exc:
        logger.warning("[desktop-capability] tool call timeout user=%s server=%s tool=%s", user_id, server_id, body.tool_name)
        raise HTTPException(status_code=504, detail="upstream mcp tool timed out") from exc
    except Exception as exc:  # noqa: BLE001 - never expose cloud credentials/errors
        logger.warning(
            "[desktop-capability] tool call failed user=%s server=%s tool=%s error_type=%s",
            user_id, server_id, body.tool_name, type(exc).__name__,
        )
        raise HTTPException(status_code=502, detail="upstream mcp tool failed") from exc
    logger.info(
        "[desktop-capability] tool call user=%s server=%s tool=%s duration_ms=%.0f",
        user_id, server_id, body.tool_name, (time.monotonic() - started) * 1000,
    )
    return success_response(data=await run_in_threadpool(capability_dependencies.public_content, user_id, result))

@router.post("/gateway/{server_id}/authorize", summary="校验本机任务工具的当前授权")
async def gateway_authorize_local(
    server_id: str,
    body: GatewayReceiptBody,
    user_id: str = Depends(capability_dependencies.require_capability_user),
):
    from core.foundation.harness.registry.gateway_tools import local_tool_allowed
    resolved = await _resolve_tool(user_id, server_id, body.tool_name, body.schema_hash)
    if resolved is None or not local_tool_allowed(resolved["target"].get("source_plugin", ""), body.tool_name):
        raise HTTPException(status_code=403, detail="local automation is not authorized")
    return success_response(data={"authorized": True})

@router.post("/gateway/{server_id}/receipt", summary="查询云端操作回执")
async def gateway_effect_receipt(
    server_id: str,
    body: GatewayReceiptBody,
    user_id: str = Depends(capability_dependencies.require_capability_user),
):
    from core.foundation.harness.registry.gateway_tools import receipt_operations
    resolved = await _resolve_tool(user_id, server_id, body.tool_name, body.schema_hash)
    operations = receipt_operations(body.tool_name)
    if resolved is None or operations is None:
        raise HTTPException(status_code=404, detail="tool not available")
    result = await run_in_threadpool(operations.lookup, user_id, server_id, body.tool_name, body.operation_id)
    return success_response(data=await run_in_threadpool(capability_dependencies.public_content, user_id, result))

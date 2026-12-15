"""User-facing MCP marketplace: browse, install, and submit private remote MCPs."""

from __future__ import annotations
from core.capabilities.mcp import oauth as oauth_module
from core.capabilities.mcp import oauth_client
from features.marketplace import mcp_listing
from features.marketplace import mcp_org
from features.marketplace import mcp_curated
from features.marketplace import mcp_installation
from features.marketplace import mcp_submissions

from typing import Dict, List, Optional

from core.auth.backend import UserContext, get_current_user
from core.auth.capabilities import require_capability, resolve_user_capabilities
from core.db.engine import get_db
from core.db.threads import run_in_session
from core.infra.exceptions import AccessDeniedError, ResourceNotFoundError
from core.infra.responses import created_response, success_response

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/mcp-market", tags=["MCP Marketplace"])


def _require_can_add_mcp(user_id: str, db: Session) -> None:
    if not resolve_user_capabilities(db, user_id).get("can_add_mcp", False):
        raise AccessDeniedError(
            message="管理员未开放自助添加 / 上架 MCP 功能",
            reason="can_add_mcp_disabled",
        )


def _require_can_install_market_mcp(user_id: str, db: Session) -> None:
    require_capability(db, user_id, "can_install_market_mcp", "管理员未开放从 MCP 市场安装功能")


@router.get("/items", summary="MCP 市场列表")
def list_items(
    fields: Optional[str] = Query(
        None, description="summary = 列表用的精简字段（不含工具清单和长介绍，详情接口再取）"
    ),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    mcp_curated.ensure_curated_market_items(db)
    return success_response(
        data=mcp_listing.list_market_items(
            db,
            owner_user_id=str(user.user_id),
            viewer_user_id=str(user.user_id),
            summary=fields == "summary",
            include_org=True,
        )
    )


@router.get("/items/{slug}", summary="MCP 市场详情")
def get_item(
    slug: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return success_response(
        data=mcp_listing.get_market_item(
            db,
            slug,
            owner_user_id=str(user.user_id),
            viewer_user_id=str(user.user_id),
        )
    )


class InstallRequest(BaseModel):
    slug: str = Field(..., min_length=1, max_length=128)
    auth_method: Optional[str] = Field(None, min_length=1, max_length=64)
    credentials: Dict[str, str] = Field(default_factory=dict)


class OAuthStartRequest(BaseModel):
    slug: str = Field(..., min_length=1, max_length=128)
    auth_method: str = Field(..., min_length=1, max_length=64)
    credentials: Dict[str, str] = Field(default_factory=dict)
    client_id: str = Field("", max_length=512)
    client_secret: str = Field("", max_length=2000)


@router.post("/oauth/start", summary="启动 MCP OAuth 登录")
async def start_oauth(
    body: OAuthStartRequest,
    request: Request,
    user: UserContext = Depends(get_current_user),
):
    user_id = str(user.user_id)

    def admit(db: Session) -> None:
        _require_can_install_market_mcp(user_id, db)
        mcp_listing.get_market_item(db, body.slug, owner_user_id=user_id, viewer_user_id=user_id)

    await run_in_session(admit)
    return success_response(
        data=await oauth_module.start_oauth_install(
            slug=body.slug,
            owner_user_id=user_id,
            installed_by=user_id,
            auth_method=body.auth_method,
            credentials=body.credentials,
            api_base=oauth_client.public_api_base(request),
            client_id=body.client_id,
            client_secret=body.client_secret,
        )
    )


@router.get("/oauth/status/{flow_id}", summary="查询 MCP OAuth 登录状态")
async def oauth_status(
    flow_id: str,
    user: UserContext = Depends(get_current_user),
):
    return success_response(
        data=await oauth_module.get_flow_status(flow_id, owner_user_id=str(user.user_id))
    )


@router.post("/oauth/cancel/{flow_id}", summary="取消 MCP OAuth 登录")
async def cancel_oauth(
    flow_id: str,
    user: UserContext = Depends(get_current_user),
):
    return success_response(
        data=await oauth_module.cancel_flow(
            flow_id,
            owner_user_id=str(user.user_id),
        )
    )


@router.get(
    "/oauth/callback",
    name="mcp_market_oauth_callback",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def oauth_callback(
    flow_id: Optional[str] = Query(None),
    code: str = Query(""),
    state: Optional[str] = Query(None),
    iss: Optional[str] = Query(None),
    error: str = Query(""),
    error_description: str = Query(""),
):
    await oauth_module.complete_callback(
        await oauth_module.resolve_callback_flow(flow_id, state),
        code=code,
        state=state,
        iss=iss,
        error=error_description or error,
    )
    return HTMLResponse(
        "<!doctype html><meta charset='utf-8'><title>OAuth</title>"
        "<p>OAuth 登录结果已返回 HugAgentOS，可以关闭此窗口。</p>"
        "<script>window.close()</script>"
    )


@router.get(
    "/oauth/client-metadata.json",
    name="mcp_market_oauth_client_metadata",
    include_in_schema=False,
)
def oauth_client_metadata():
    """Public OAuth client metadata document (CIMD); its URL is our client_id.

    Authorization servers fetch it without credentials.  It only exists when
    MCP_OAUTH_PUBLIC_BASE_URL is HTTPS, because the document must name the
    exact URL it was fetched from.
    """
    document = oauth_client.client_metadata_document()
    if document is None:
        raise ResourceNotFoundError("oauth_client_metadata", "cimd")
    return JSONResponse(document, headers={"Cache-Control": "public, max-age=300"})


@router.post("/install", status_code=201, summary="安装市场 MCP 为私有实例")
async def install_item(
    body: InstallRequest,
    user: UserContext = Depends(get_current_user),
):
    user_id = str(user.user_id)
    await run_in_session(lambda db: _require_can_install_market_mcp(user_id, db))
    if mcp_org.is_org_slug(body.slug):
        return created_response(
            data=await run_in_session(lambda db: mcp_org.install_org_item(db, body.slug, user_id))
        )
    result = await mcp_installation.install_market_item(
        body.slug,
        owner_user_id=user_id,
        installed_by=user_id,
        credentials=body.credentials,
        auth_method=body.auth_method,
    )
    return created_response(data=result)


class SubmissionRequest(BaseModel):
    source_server_id: str = Field(..., min_length=1, max_length=100)
    category: str = Field(..., min_length=1, max_length=64)
    version: str = Field("1.0.0", min_length=1, max_length=50)
    summary: str = Field("", max_length=2000)
    note: str = Field("", max_length=2000)
    tags: List[str] = Field(default_factory=list, max_length=20)


@router.post("/submissions", status_code=201, summary="申请把私有 MCP 上架市场")
async def submit_item(
    body: SubmissionRequest,
    user: UserContext = Depends(get_current_user),
):
    user_id = str(user.user_id)
    await run_in_session(lambda db: _require_can_add_mcp(user_id, db))
    result = await mcp_submissions.submit_to_marketplace(
        body.source_server_id,
        owner_user_id=user_id,
        submitter_name=user.username or "",
        category=body.category,
        version=body.version,
        summary=body.summary,
        note=body.note,
        tags=body.tags,
    )
    return created_response(data=result)


@router.get("/submissions", summary="我的 MCP 上架申请")
def list_my_submissions(
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return success_response(data={"items": mcp_submissions.list_my_submissions(db, str(user.user_id))})


@router.delete("/submissions/{submission_id}", summary="撤回 MCP 上架申请")
def withdraw_submission(
    submission_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    user_id = str(user.user_id)
    _require_can_add_mcp(user_id, db)
    mcp_submissions.withdraw_submission(db, submission_id, user_id)
    return success_response(data={"submission_id": submission_id, "withdrawn": True})

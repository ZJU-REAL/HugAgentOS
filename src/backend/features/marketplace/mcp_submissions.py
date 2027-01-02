"""MCP marketplace submission and review workflow."""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional

from core.capabilities.constants import KIND_MCP
from core.capabilities.mcp.tool_metadata import tool_snapshot_hash
from core.capabilities.mcp.probe import probe_mcp_connectivity
from core.capabilities.mcp.network import validate_remote_mcp_url
from core.capabilities.mcp.connection import decrypt_mcp_headers, mcp_oauth_bundle_storage_key
from core.foundation.db.models import AdminMcpServer
from core.foundation.db.threads import run_in_session
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.foundation.infra.time import utc_now
from features.marketplace import edition as ml, mcp_oauth_clients, mcp_validation, mcp_versions
from features.marketplace.models import McpMarketInstallation, McpMarketItem, McpMarketSubmission
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

_ALREADY_PENDING = "该 MCP 已有待审核的上架申请"


def _active_submission_query(db: Session):
    return db.query(McpMarketSubmission).filter(McpMarketSubmission.deleted_at.is_(None))


def _require_submission(db: Session, submission_id: str, *, owner_user_id: Optional[str] = None) -> McpMarketSubmission:
    q = _active_submission_query(db).filter(McpMarketSubmission.submission_id == submission_id)
    if owner_user_id is not None:
        q = q.filter(McpMarketSubmission.owner_user_id == owner_user_id)
    row = q.first()
    if not row:
        raise ResourceNotFoundError("mcp_market_submission", submission_id)
    return row


def _store_tools(db: Session, server_id: str, tools) -> None:
    source = db.query(AdminMcpServer).filter(AdminMcpServer.server_id == server_id).first()
    if source is not None:
        source.tools_json = tools


def _refuse_second_submission(db: Session, source_server_id: str, owner_user_id: str) -> None:
    if _active_submission_query(db).filter(
        McpMarketSubmission.source_server_id == source_server_id,
        McpMarketSubmission.owner_user_id == owner_user_id,
        McpMarketSubmission.status == "pending",
    ).first():
        raise BadRequestError(message=_ALREADY_PENDING)


def _submittable(db: Session, source_server_id: str, owner_user_id: str) -> AdminMcpServer:
    row = db.query(AdminMcpServer).filter(
        AdminMcpServer.server_id == source_server_id, AdminMcpServer.owner_user_id == owner_user_id,
    ).first()
    if not row:
        raise ResourceNotFoundError("private_mcp_server", source_server_id)
    if row.transport not in ("streamable_http", "sse") or not row.url:
        raise BadRequestError(message="只有远程 HTTP/SSE MCP 可以申请上架")
    if (row.extra_config or {}).get("market_slug") or db.query(McpMarketInstallation.install_id).filter(McpMarketInstallation.server_id == row.server_id).first():
        raise BadRequestError(message="从 MCP 市场安装的实例不能再次申请上架")
    _refuse_second_submission(db, source_server_id, owner_user_id)
    db.expunge(row)
    return row


async def _validate_and_probe(server: AdminMcpServer, *, error_prefix: str) -> List[Any]:
    await validate_remote_mcp_url(
        server.url or "", allow_private_network=mcp_validation.self_service_private_network_allowed(), require_https=False,
    )
    ok, error = await probe_mcp_connectivity(server, validate=True)
    if not ok:
        raise BadRequestError(message=f"{error_prefix}{error}")
    return list(server.tools_json or [])


async def submit_to_marketplace(
    source_server_id: str, *, owner_user_id: str, submitter_name: str, category: str,
    version: str, summary: str = "", note: str = "", tags: Optional[List[str]] = None,
) -> Dict[str, Any]:
    row = await run_in_session(_submittable, source_server_id, owner_user_id)
    tools = await _validate_and_probe(row, error_prefix="MCP 上架检测失败：")
    if not tools:
        raise BadRequestError(message="MCP 未发现任何工具，不能申请上架")
    return await run_in_session(_record_submission, row, tools, owner_user_id, submitter_name, category, version, summary, note, tags)


def _record_submission(db: Session, row, tools, owner_user_id, submitter_name, category, version, summary, note, tags) -> Dict[str, Any]:
    # The probe took up to a minute; a second click may have been recorded meanwhile.
    _refuse_second_submission(db, row.server_id, owner_user_id)
    _store_tools(db, row.server_id, tools)
    template_url, auth_schema = mcp_validation.credential_free_connection(row)
    oauth_raw = decrypt_mcp_headers(row.headers).get(mcp_oauth_bundle_storage_key())
    auth_config = mcp_oauth_clients.submission_auth_config(json.loads(oauth_raw)) if oauth_raw else None
    now = utc_now()
    sub = McpMarketSubmission(
        submission_id=f"mcpsub_{uuid.uuid4().hex}", slug=mcp_validation.source_slug(db, row, owner_user_id),
        source_server_id=row.server_id, owner_user_id=owner_user_id, submitter_name=submitter_name or "",
        display_name=row.display_name, description=(summary or row.description or "").strip(),
        user_intro=row.user_intro, category=mcp_validation.validate_category(category),
        tags=list(dict.fromkeys(str(t).strip() for t in (tags or []) if str(t).strip())),
        icon=row.icon, version=mcp_validation.normalize_version(version), transport=row.transport,
        url=template_url, auth_schema=auth_schema,
        auth_config=mcp_validation.normalize_auth_config(auth_config, auth_schema),
        tools_json=tools, tool_hash=tool_snapshot_hash(tools), note=(note or "").strip(),
        status="pending", created_at=now, updated_at=now,
    )
    db.add(sub)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if "uq_mcp_market_submissions_pending" in str(exc) or "mcp_market_submissions.source_server_id" in str(exc):
            raise BadRequestError(message=_ALREADY_PENDING) from exc
        raise
    db.refresh(sub)
    return submission_dict(sub)


def submission_dict(row: McpMarketSubmission, *, detail: bool = False) -> Dict[str, Any]:
    auth_schema = list(row.auth_schema or [])
    data: Dict[str, Any] = {
        "submission_id": row.submission_id, "slug": row.slug, "source_server_id": row.source_server_id,
        "owner_user_id": row.owner_user_id, "submitter_name": row.submitter_name or "",
        "display_name": row.display_name, "description": row.description or "", "category": row.category,
        "tags": list(row.tags or []), "icon": row.icon or "", "version": row.version,
        "transport": row.transport, "url_origin": mcp_validation.safe_origin(row.url),
        "auth_schema": auth_schema, "auth_config": mcp_validation.normalize_auth_config(row.auth_config, auth_schema),
        "tool_count": len(row.tools_json or []), "tool_hash": row.tool_hash,
        "listing_notice": dict(row.listing_notice or {}), "note": row.note or "", "status": row.status,
        "review_note": row.review_note or "", "reviewed_by": row.reviewed_by,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    if detail:
        data.update(user_intro=row.user_intro or "", url=row.url, tools=list(row.tools_json or []))
    return data


def list_my_submissions(db: Session, owner_user_id: str) -> List[Dict[str, Any]]:
    rows = _active_submission_query(db).filter(McpMarketSubmission.owner_user_id == owner_user_id).order_by(McpMarketSubmission.created_at.desc()).all()
    return [submission_dict(r) for r in rows]


def withdraw_submission(db: Session, submission_id: str, owner_user_id: str) -> None:
    row = _require_submission(db, submission_id, owner_user_id=owner_user_id)
    if row.status != "pending":
        raise BadRequestError(message="只有待审核申请可以撤回")
    now = utc_now()
    row.status, row.deleted_at, row.updated_at = "withdrawn", now, now
    db.commit()


def list_submissions(db: Session, status: Optional[str] = None) -> List[Dict[str, Any]]:
    q = _active_submission_query(db)
    if status:
        q = q.filter(McpMarketSubmission.status == status)
    return [submission_dict(r) for r in q.order_by(McpMarketSubmission.created_at.desc()).all()]


def get_submission(db: Session, submission_id: str) -> Dict[str, Any]:
    return submission_dict(_require_submission(db, submission_id), detail=True)


def _reviewable(db: Session, submission_id: str, approve: bool) -> McpMarketSubmission:
    row = _require_submission(db, submission_id)
    if (approve and row.status != "pending") or (not approve and row.status not in ("pending", "approved")):
        raise BadRequestError(message="该申请当前状态不可审核")
    return row


def _review_source(db: Session, submission_id: str) -> AdminMcpServer:
    row = _reviewable(db, submission_id, True)
    source = db.query(AdminMcpServer).filter(
        AdminMcpServer.server_id == row.source_server_id, AdminMcpServer.owner_user_id == row.owner_user_id,
    ).first()
    if not source:
        raise BadRequestError(message="申请人的原始 MCP 已删除，不能通过审核")
    src_url, src_schema = mcp_validation.credential_free_connection(source)
    if source.transport != row.transport or src_url.strip() != row.url.strip():
        raise BadRequestError(message="MCP 连接地址或传输方式已变化，请申请人重新提交")
    if src_schema != list(row.auth_schema or []):
        raise BadRequestError(message="MCP 认证参数已变化，请申请人重新提交")
    db.expunge(source)
    return source


async def review_submission(
    submission_id: str, *, approve: bool, review_note: str = "", category: str = "", reviewed_by: Optional[str] = None,
) -> Dict[str, Any]:
    tools = await _validate_and_probe(await run_in_session(_review_source, submission_id), error_prefix="MCP 审核复检失败：") if approve else None
    return await run_in_session(_record_review, submission_id, approve, tools, review_note, category, reviewed_by)


def _record_review(db: Session, submission_id, approve, tools, review_note, category, reviewed_by):
    row = _reviewable(db, submission_id, approve)
    now = utc_now()
    if approve:
        if tool_snapshot_hash(tools or []) != row.tool_hash:
            raise BadRequestError(message="MCP 工具或参数结构已变化，请申请人重新提交")
        _store_tools(db, row.source_server_id, tools)
        auth_schema = list(row.auth_schema or [])
        mcp_versions.publish_snapshot(
            db, slug=row.slug, display_name=row.display_name, description=row.description,
            user_intro=row.user_intro, category=category or row.category, tags=list(row.tags or []),
            icon=row.icon, publisher_id=row.owner_user_id, publisher_name=row.submitter_name,
            source="community", version=row.version, transport=row.transport, url=row.url,
            auth_schema=auth_schema, auth_config=mcp_validation.normalize_auth_config(row.auth_config, auth_schema),
            tools=list(row.tools_json or []), source_server_id=row.source_server_id, approved_by=reviewed_by,
        )
        row.status = "approved"
    else:
        row.status = "rejected"
        item = db.query(McpMarketItem).filter(McpMarketItem.slug == row.slug).first()
        if item:
            item.deleted_at = item.updated_at = now
            ml.set_listing_enabled(db, KIND_MCP, row.slug, False, updated_by=reviewed_by)
    row.review_note, row.reviewed_by, row.reviewed_at, row.updated_at = (review_note or "").strip(), reviewed_by, now, now
    db.commit()
    if approve:
        ml.set_listing_enabled(db, KIND_MCP, row.slug, True, updated_by=reviewed_by)
    return submission_dict(row, detail=True)

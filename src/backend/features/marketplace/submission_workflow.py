"""Shared submission lifecycle helpers for skill and agent marketplaces."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.infra.time import utc_now
from fastapi import HTTPException
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
_STATUS_SORT_ORDER = {"pending": 0, "approved": 1, "rejected": 2}


@dataclass(frozen=True)
class SubmissionSpec:
    model: Any
    to_dict: Callable[..., Dict[str, Any]]
    resource_name: str
    approved_withdraw_message: str
    validate_category: Callable[[str], str]
    reviewed_log_event: str


def existing_slugs(db: Session, market_dir: Path, model: Any) -> set:
    slugs = {c.name for c in market_dir.iterdir() if c.is_dir()} if market_dir.is_dir() else set()
    slugs.update(r[0] for r in db.query(model.slug).all())
    return slugs


def unique_slug(base: str, taken: set) -> str:
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


def base_submission_dict(sub: Any, default_category: str) -> Dict[str, Any]:
    return {
        "submission_id": sub.submission_id, "slug": sub.slug, "owner_user_id": sub.owner_user_id,
        "submitter_name": sub.submitter_name or "", "summary": sub.summary or "",
        "category": sub.category or default_category, "tags": list(sub.tags or []),
        "version": sub.version or "1.0.0", "note": sub.note or "", "status": sub.status,
        "review_note": sub.review_note or "",
        "reviewed_at": sub.reviewed_at.isoformat() if sub.reviewed_at else None,
        "created_at": sub.created_at.isoformat() if sub.created_at else None,
    }


def ensure_no_active_submission(
    db: Session, model: Any, target_column: Any, target_id: str, owner_user_id: str, item_label: str,
) -> None:
    active = db.query(model).filter(
        target_column == target_id, model.owner_user_id == owner_user_id, model.status.in_(["pending", "approved"]),
    ).first()
    if active is not None:
        state = "待审核" if active.status == "pending" else "已上架"
        raise HTTPException(status_code=409, detail=f"该{item_label}已有{state}的上架申请")


def list_my_submissions(db: Session, spec: SubmissionSpec, owner_user_id: str) -> List[Dict[str, Any]]:
    rows = db.query(spec.model).filter(spec.model.owner_user_id == owner_user_id).order_by(spec.model.created_at.desc()).all()
    return [spec.to_dict(r) for r in rows]


def withdraw_submission(db: Session, spec: SubmissionSpec, submission_id: str, owner_user_id: str) -> None:
    sub = db.query(spec.model).filter(spec.model.submission_id == submission_id, spec.model.owner_user_id == owner_user_id).first()
    if sub is None:
        raise ResourceNotFoundError(spec.resource_name, submission_id)
    if sub.status == "approved":
        raise BadRequestError(message=spec.approved_withdraw_message)
    db.delete(sub)
    db.commit()


def list_submissions(db: Session, spec: SubmissionSpec, status: Optional[str] = None) -> List[Dict[str, Any]]:
    q = db.query(spec.model)
    if status:
        q = q.filter(spec.model.status == status)
    rows = q.order_by(spec.model.created_at.desc()).all()
    rows.sort(key=lambda r: _STATUS_SORT_ORDER.get(r.status, 3))
    return [spec.to_dict(r) for r in rows]


def _require_submission(db: Session, spec: SubmissionSpec, submission_id: str) -> Any:
    sub = db.query(spec.model).filter(spec.model.submission_id == submission_id).first()
    if sub is None:
        raise ResourceNotFoundError(spec.resource_name, submission_id)
    return sub


def get_submission(db: Session, spec: SubmissionSpec, submission_id: str) -> Dict[str, Any]:
    return spec.to_dict(_require_submission(db, spec, submission_id), with_content=True)


def review_submission(
    db: Session, spec: SubmissionSpec, submission_id: str, *, approve: bool, review_note: str = "", category: str = "",
) -> Dict[str, Any]:
    sub = _require_submission(db, spec, submission_id)
    if approve and sub.status != "pending":
        state = "已上架" if sub.status == "approved" else "已驳回"
        raise HTTPException(status_code=409, detail=f"该申请{state}，不能重复审核通过（如需重新上架请让用户重新提交）")
    if not approve and sub.status == "rejected":
        raise HTTPException(status_code=409, detail="该申请已是驳回状态")
    sub.status = "approved" if approve else "rejected"
    sub.review_note = (review_note or "").strip()
    if approve and (category or "").strip():
        sub.category = spec.validate_category(category)
    sub.reviewed_at = sub.updated_at = utc_now()
    db.commit()
    logger.info("%s: id=%s slug=%s status=%s", spec.reviewed_log_event, sub.submission_id, sub.slug, sub.status)
    return spec.to_dict(sub)


def read_json_bundle(base_dir: Path, slug: str, filename: str, required_key: str, label: str) -> Optional[Dict[str, Any]]:
    if not slug or "/" in slug or ".." in slug:
        return None
    path = base_dir / slug / filename
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s broken: %s (%s)", label, slug, exc)
        return None
    if not isinstance(data, dict) or not data.get(required_key):
        return None
    data.setdefault("slug", slug)
    return data


def approved_submissions(db: Session, model: Any) -> List[Any]:
    return db.query(model).filter(model.status == "approved").order_by(model.created_at.desc()).all()


def get_approved_submission(db: Session, model: Any, slug: str) -> Optional[Any]:
    return db.query(model).filter(model.slug == slug, model.status == "approved").first()


def merge_categories(fixed: Any, items: List[Dict[str, Any]]) -> List[str]:
    seen = list(fixed)
    for it in items:
        if it["category"] not in seen:
            seen.append(it["category"])
    return seen

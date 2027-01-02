from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional, Tuple

from core.capabilities.constants import SECRETS_FILENAME
from core.capabilities.skills import zip_reader
from core.capabilities.skills.skill_spec import load_skill_metadata_from_str
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.foundation.infra.time import utc_now
from core.ontology.build_validator import ensure_ontology_build_valid
from features.marketplace import skill_metadata, skill_submission_data
from features.marketplace.constants import ADMIN_UPLOAD_OWNER
from features.marketplace.models import MarketplaceSubmission
import features.marketplace.versions.store as store
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

logger = logging.getLogger(__name__)


def upsert_admin_submission(
    db: Session, *, skill_id: str, skill_content: str, display_name: str, summary: str, category: str,
    tags: List[str], version: str, extra_files: Dict[str, str], note: str, submitter_name: str,
    user_intro: Optional[str] = None,
) -> Tuple[str, str]:
    category = skill_metadata.validate_category(category)
    snapshot_files = dict(extra_files)
    snapshot_files.pop(SECRETS_FILENAME, None)
    now = utc_now()
    existing = db.query(MarketplaceSubmission).filter(
        MarketplaceSubmission.skill_id == skill_id, MarketplaceSubmission.owner_user_id == ADMIN_UPLOAD_OWNER,
    ).first()
    clean_intro = str(user_intro or "").strip() or None
    if existing is not None:
        existing.display_name, existing.summary, existing.user_intro = display_name, summary, clean_intro
        existing.category, existing.tags, existing.version = category, list(tags or []), version or "1.0.0"
        existing.skill_content, existing.extra_files, existing.note = skill_content, snapshot_files, note
        existing.status, existing.review_note, existing.reviewed_at, existing.updated_at = "approved", "", now, now
        flag_modified(existing, "tags")
        flag_modified(existing, "extra_files")
        return existing.slug, "updated"

    slug = skill_submission_data.derive_slug(db, skill_id, ADMIN_UPLOAD_OWNER)
    db.add(MarketplaceSubmission(
        submission_id=f"mkadm_{uuid.uuid4().hex[:16]}", slug=slug, skill_id=skill_id,
        owner_user_id=ADMIN_UPLOAD_OWNER, submitter_name=(submitter_name or "").strip(),
        display_name=display_name, summary=summary, user_intro=clean_intro, category=category,
        tags=list(tags or []), version=version or "1.0.0", note=note, skill_content=skill_content,
        extra_files=snapshot_files, status="approved", reviewed_at=now, created_at=now, updated_at=now,
    ))
    return slug, "published"


def publish_skill_zip_to_marketplace(
    db: Session, data: bytes, *, category: str, display_name: str = "", summary: str = "", submitter_name: str = "管理员上传",
) -> Dict[str, Any]:
    parsed = zip_reader.parse_skill_zip(data)
    meta = parsed["meta"]
    name = (display_name or "").strip() or meta.name or parsed["skill_id"]
    desc = (summary or "").strip() or meta.description or ""
    ensure_ontology_build_valid(
        db, asset_type="skill", name=name, description=desc, instructions=parsed["skill_content"],
        tool_names=list(meta.allowed_tools or []), ontology_tags=list(meta.tags or []),
    )
    slug, action = upsert_admin_submission(
        db, skill_id=parsed["skill_id"], skill_content=parsed["skill_content"], display_name=name,
        summary=desc, category=category, tags=list(meta.tags or []), version=meta.version or "1.0.0",
        extra_files=parsed["extra_files"], note="管理员上传，免审核直接上架", submitter_name=submitter_name,
    )
    db.commit()
    logger.info("marketplace_skill_admin_%s: skill=%s slug=%s", action, parsed["skill_id"], slug)
    return {
        "slug": slug, "skill_id": parsed["skill_id"], "display_name": name,
        "category": skill_metadata.validate_category(category),
        "stored_files": len([k for k in parsed["extra_files"] if k != SECRETS_FILENAME]),
        "skipped": parsed["skipped"], "action": action,
        "message": "技能已上架技能市场" if action == "published" else "技能市场内容已更新",
    }


def publish_skill_to_marketplace(
    db: Session, *, skill_id: str, skill_content: str, display_name: str, description: str, version: str,
    tags: List[str], category: str, user_intro: Optional[str] = None, submitter_name: str = "管理员新建",
) -> Dict[str, Any]:
    name = (display_name or "").strip() or skill_id
    try:
        meta = load_skill_metadata_from_str(skill_content, skill_id)
        allowed_tools, parsed_desc = list(meta.allowed_tools or []), meta.description or ""
    except Exception:
        allowed_tools, parsed_desc = [], ""
    ensure_ontology_build_valid(
        db, asset_type="skill", name=name, description=description or parsed_desc,
        instructions=skill_content, tool_names=allowed_tools, ontology_tags=list(tags or []),
    )
    slug, action = upsert_admin_submission(
        db, skill_id=skill_id, skill_content=skill_content, display_name=name, summary=(description or "").strip(),
        category=category, tags=list(tags or []), version=version or "1.0.0", extra_files={},
        note="管理员新建，免审核直接上架", submitter_name=submitter_name, user_intro=user_intro,
    )
    db.commit()
    logger.info("marketplace_skill_admin_%s: skill=%s slug=%s (form)", action, skill_id, slug)
    return {
        "slug": slug, "skill_id": skill_id, "display_name": name,
        "category": skill_metadata.validate_category(category), "action": action,
        "message": "技能已上架技能市场" if action == "published" else "技能市场内容已更新",
    }


def delete_marketplace_skill(db: Session, slug: str) -> Dict[str, Any]:
    if skill_metadata.read_manifest(slug) is not None:
        raise BadRequestError(message="预置技能随仓库发布，不可在线删除")
    sub = db.query(MarketplaceSubmission).filter(MarketplaceSubmission.slug == slug).first()
    if sub is None:
        raise ResourceNotFoundError("marketplace_skill", slug)
    skill_id, owner = sub.skill_id, sub.owner_user_id
    db.delete(sub)
    store.forget(db, "skill", slug)
    db.commit()
    logger.info("marketplace_skill_deleted: slug=%s skill=%s owner=%s", slug, skill_id, owner)
    return {"slug": slug, "deleted": True}

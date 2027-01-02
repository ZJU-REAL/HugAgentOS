from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional

from core.capabilities.constants import KIND_AGENT
from core.foundation.db.models import UserAgent
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.foundation.infra.time import utc_now
from features.marketplace import agent_catalog, agent_submission_data, edition as ml
from features.marketplace.agent_categories import validate_category
from features.marketplace.constants import ADMIN_UPLOAD_OWNER
from features.marketplace.models import AgentMarketSubmission
import features.marketplace.versions.store as store
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

logger = logging.getLogger(__name__)


def publish_agent_to_market(
    db: Session, agent_id: str, *, category: str, summary: str = "", submitter_name: str = "管理员上传",
) -> Dict[str, Any]:
    category = validate_category(category)
    agent = db.query(UserAgent).filter(UserAgent.agent_id == agent_id).first()
    if agent is None:
        raise ResourceNotFoundError("user_agent", agent_id)
    now = utc_now()
    existing = db.query(AgentMarketSubmission).filter(
        AgentMarketSubmission.agent_id == agent_id, AgentMarketSubmission.owner_user_id == ADMIN_UPLOAD_OWNER,
    ).first()
    summary = (summary or "").strip() or (agent.description or "")
    mc_snap = agent_submission_data.model_config_snapshot(agent)
    bind_snap = agent_submission_data.bindings_snapshot(agent)
    tags = list((agent.extra_config or {}).get("ontology_tags") or [])
    if existing is not None:
        existing.name, existing.avatar, existing.description = agent.name, agent.avatar, agent.description or ""
        existing.summary, existing.category = summary, category
        existing.system_prompt, existing.welcome_message = agent.system_prompt or "", agent.welcome_message or ""
        existing.suggested_questions = list(agent.suggested_questions or [])
        existing.model_config_snapshot, existing.bindings_snapshot, existing.tags = mc_snap, bind_snap, tags
        existing.status, existing.review_note, existing.reviewed_at, existing.updated_at = "approved", "", now, now
        for col in ("suggested_questions", "model_config_snapshot", "bindings_snapshot", "tags"):
            flag_modified(existing, col)
        db.commit()
        return {"slug": existing.slug, "action": "updated", "message": "子智能体市场内容已更新"}

    sub = agent_submission_data.new_submission(
        submission_id=f"aadm_{uuid.uuid4().hex[:16]}", slug=agent_submission_data.derive_slug(db, agent.name),
        agent_id=agent_id, owner_user_id=ADMIN_UPLOAD_OWNER, submitter_name=submitter_name,
        name=agent.name, avatar=agent.avatar, description=agent.description or "", summary=summary,
        category=category, note="管理员上传，免审核直接上架", system_prompt=agent.system_prompt or "",
        welcome_message=agent.welcome_message or "", suggested_questions=agent.suggested_questions,
        model_config_snapshot=mc_snap, bindings_snapshot=bind_snap, tags=tags, status="approved", reviewed_at=now,
    )
    db.add(sub)
    db.commit()
    logger.info("agent_market_admin_published: agent=%s slug=%s", agent_id, sub.slug)
    return {"slug": sub.slug, "action": "published", "message": "子智能体已上架市场"}


def create_market_agent(
    db: Session, *, name: str, category: str, avatar: str = "", description: str = "", summary: str = "",
    system_prompt: str = "", welcome_message: str = "", suggested_questions: Optional[List[str]] = None,
    bindings: Optional[Dict[str, Any]] = None, model_config: Optional[Dict[str, Any]] = None,
    tags: Optional[List[str]] = None, submitter_name: str = "管理员上传",
) -> Dict[str, Any]:
    sub = agent_submission_data.new_submission(
        submission_id=f"aadm_{uuid.uuid4().hex[:16]}", slug=agent_submission_data.derive_slug(db, name),
        agent_id=f"__market__{uuid.uuid4().hex[:12]}", owner_user_id=ADMIN_UPLOAD_OWNER,
        submitter_name=submitter_name, name=name, avatar=avatar or "", description=description or "",
        summary=(summary or "").strip() or (description or ""), category=validate_category(category),
        note="管理员创建，直接上架", system_prompt=system_prompt or "", welcome_message=welcome_message or "",
        suggested_questions=suggested_questions, model_config_snapshot=model_config,
        bindings_snapshot=bindings, tags=tags, status="approved", reviewed_at=utc_now(),
    )
    db.add(sub)
    db.commit()
    logger.info("agent_market_admin_created: slug=%s name=%s", sub.slug, name)
    return {"slug": sub.slug, "action": "created", "message": "子智能体已上架子智能体市场"}


def delete_market_agent(db: Session, slug: str) -> Dict[str, Any]:
    if agent_catalog.read_bundle(slug) is not None:
        raise BadRequestError(message="预置子智能体随仓库发布，不可在线删除")
    sub = db.query(AgentMarketSubmission).filter(AgentMarketSubmission.slug == slug).first()
    if sub is None:
        raise ResourceNotFoundError("marketplace_agent", slug)
    db.delete(sub)
    store.forget(db, "agent", slug)
    db.commit()
    logger.info("agent_market_deleted: slug=%s", slug)
    return {"slug": slug, "deleted": True}


def set_market_agent_enabled(db: Session, slug: str, enabled: bool, *, updated_by: Optional[str] = None) -> Dict[str, Any]:
    return ml.set_listing_enabled(db, KIND_AGENT, slug, enabled, updated_by=updated_by)

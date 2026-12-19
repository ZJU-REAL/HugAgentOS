"""agent submissions responsibilities."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional

from features.marketplace import agent_submission_data, submission_workflow as wf
from features.marketplace.agent_categories import validate_category
from features.marketplace.models import AgentMarketSubmission
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_SPEC = wf.SubmissionSpec(
    model=AgentMarketSubmission, to_dict=agent_submission_data.submission_to_dict,
    resource_name="agent_market_submission", approved_withdraw_message="子智能体已上架，如需下架请联系管理员",
    validate_category=validate_category, reviewed_log_event="agent_market_submission_reviewed",
)


def submit_to_marketplace(
    db: Session, agent_id: str, *, owner_user_id: str, submitter_name: str = "",
    note: str = "", category: str = "", summary: str = "",
) -> Dict[str, Any]:
    agent = agent_submission_data.owned_agent(db, agent_id, owner_user_id)
    wf.ensure_no_active_submission(db, AgentMarketSubmission, AgentMarketSubmission.agent_id, agent_id, owner_user_id, "子智能体")
    sub = agent_submission_data.new_submission(
        submission_id=f"asub_{uuid.uuid4().hex[:16]}", slug=agent_submission_data.derive_slug(db, agent.name),
        agent_id=agent_id, owner_user_id=owner_user_id, submitter_name=submitter_name,
        name=agent.name, avatar=agent.avatar, description=agent.description or "",
        summary=(summary or "").strip() or (agent.description or ""), category=validate_category(category),
        note=note, system_prompt=agent.system_prompt or "", welcome_message=agent.welcome_message or "",
        suggested_questions=agent.suggested_questions,
        model_config_snapshot=agent_submission_data.model_config_snapshot(agent),
        bindings_snapshot=agent_submission_data.bindings_snapshot(agent),
        tags=list((agent.extra_config or {}).get("ontology_tags") or []), status="pending",
    )
    db.add(sub)
    db.commit()
    logger.info("agent_market_submission_created: id=%s agent=%s owner=%s slug=%s", sub.submission_id, agent_id, owner_user_id, sub.slug)
    return agent_submission_data.submission_to_dict(sub)


def list_my_submissions(db: Session, owner_user_id: str) -> List[Dict[str, Any]]:
    return wf.list_my_submissions(db, _SPEC, owner_user_id)


def withdraw_submission(db: Session, submission_id: str, owner_user_id: str) -> None:
    wf.withdraw_submission(db, _SPEC, submission_id, owner_user_id)


def list_submissions(db: Session, status: Optional[str] = None) -> List[Dict[str, Any]]:
    return wf.list_submissions(db, _SPEC, status)


def get_submission(db: Session, submission_id: str) -> Dict[str, Any]:
    return wf.get_submission(db, _SPEC, submission_id)


def review_submission(
    db: Session, submission_id: str, *, approve: bool, review_note: str = "", category: str = "",
) -> Dict[str, Any]:
    return wf.review_submission(db, _SPEC, submission_id, approve=approve, review_note=review_note, category=category)

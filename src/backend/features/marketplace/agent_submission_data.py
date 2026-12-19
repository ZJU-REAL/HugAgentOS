"""agent submission data responsibilities."""
from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from core.db.models import UserAgent
from core.infra.exceptions import ResourceNotFoundError
from core.infra.time import utc_now
from features.marketplace import agent_metadata, constants, submission_workflow as wf
from features.marketplace.constants import DEFAULT_AGENT_CATEGORY
from features.marketplace.models import AgentMarketSubmission
from sqlalchemy.orm import Session


def existing_slugs(db: Session) -> set:
    return wf.existing_slugs(db, constants.AGENT_MARKET_DIR, AgentMarketSubmission)


def derive_slug(db: Session, name: str) -> str:
    base = re.sub(r"[^a-z0-9_-]+", "-", (name or "").lower()).strip("-") or f"agent-{uuid.uuid4().hex[:8]}"
    return wf.unique_slug(base, existing_slugs(db))


def model_config_snapshot(agent: UserAgent) -> Dict[str, Any]:
    return {
        "temperature": float(agent.temperature) if agent.temperature is not None else None,
        "max_tokens": agent.max_tokens, "max_iters": agent.max_iters, "timeout": agent.timeout,
    }


def bindings_snapshot(agent: UserAgent) -> Dict[str, List[str]]:
    return {
        "skill_ids": list(agent.skill_ids or []), "mcp_server_ids": list(agent.mcp_server_ids or []),
        "plugin_ids": list(agent.plugin_ids or []), "kb_ids": list(agent.kb_ids or []),
    }


def submission_to_dict(sub: AgentMarketSubmission, *, with_content: bool = False) -> Dict[str, Any]:
    data = {
        **wf.base_submission_dict(sub, DEFAULT_AGENT_CATEGORY),
        "agent_id": sub.agent_id, "name": sub.name, "avatar": sub.avatar or "", "description": sub.description or "",
    }
    if with_content:
        data.update({
            "system_prompt": sub.system_prompt or "", "welcome_message": sub.welcome_message or "",
            "suggested_questions": list(sub.suggested_questions or []),
            "bindings": agent_metadata.normalize_binding_lists(sub.bindings_snapshot),
        })
    return data


def owned_agent(db: Session, agent_id: str, owner_user_id: str) -> UserAgent:
    agent = db.query(UserAgent).filter(
        UserAgent.agent_id == agent_id, UserAgent.owner_type == "user", UserAgent.user_id == owner_user_id,
    ).first()
    if agent is None:
        raise ResourceNotFoundError("user_agent", agent_id)
    return agent


def new_submission(
    *, submission_id: str, slug: str, agent_id: str, owner_user_id: str, name: str, category: str, status: str,
    submitter_name: str = "", avatar: Optional[str] = None, description: str = "", summary: str = "",
    note: str = "", system_prompt: str = "", welcome_message: str = "",
    suggested_questions: Optional[List[str]] = None, model_config_snapshot: Optional[Dict[str, Any]] = None,
    bindings_snapshot: Optional[Dict[str, Any]] = None, tags: Optional[List[str]] = None,
    reviewed_at: Optional[datetime] = None,
) -> AgentMarketSubmission:
    now = utc_now()
    return AgentMarketSubmission(
        submission_id=submission_id, slug=slug, agent_id=agent_id, owner_user_id=owner_user_id,
        submitter_name=(submitter_name or "").strip(), name=name, avatar=avatar,
        description=description or "", summary=summary or "", category=category,
        tags=list(tags or []), version="1.0.0", note=(note or "").strip(),
        system_prompt=system_prompt or "", welcome_message=welcome_message or "",
        suggested_questions=list(suggested_questions or []),
        model_config_snapshot=dict(model_config_snapshot or {}),
        bindings_snapshot=agent_metadata.normalize_binding_lists(bindings_snapshot),
        status=status, reviewed_at=reviewed_at, created_at=now, updated_at=now,
    )

"""Sub-agent marketplace catalog: bundled and approved community agents, categories and detail."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from core.capabilities.constants import KIND_AGENT
from core.infra.exceptions import ResourceNotFoundError
from features.marketplace import agent_metadata, constants, edition as ml, submission_workflow as wf
from features.marketplace.constants import AGENT_MARKETPLACE_CATEGORIES
from features.marketplace.models import AgentMarketSubmission
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
AGENT_JSON = "agent.json"


def read_bundle(slug: str) -> Optional[Dict[str, Any]]:
    return wf.read_json_bundle(constants.AGENT_MARKET_DIR, slug, AGENT_JSON, "name", "agent market bundle")


def approved_submissions(db: Session) -> List[AgentMarketSubmission]:
    return wf.approved_submissions(db, AgentMarketSubmission)


def get_approved_submission(db: Session, slug: str) -> Optional[AgentMarketSubmission]:
    return wf.get_approved_submission(db, AgentMarketSubmission, slug)


def list_marketplace_agents(
    db: Session, *, include_disabled: bool = False, viewer_user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    if constants.AGENT_MARKET_DIR.is_dir():
        for child in sorted(constants.AGENT_MARKET_DIR.iterdir()):
            if child.is_dir() and (b := read_bundle(child.name)):
                items.append(agent_metadata.bundle_public_meta(b))
    items.sort(key=lambda x: (0 if x["featured"] else 1, x["slug"]))
    items.extend(agent_metadata.submission_public_meta(s) for s in approved_submissions(db))
    return ml.annotate_and_filter(db, KIND_AGENT, items, id_key="slug", include_disabled=include_disabled, viewer_user_id=viewer_user_id)


def categories_from_items(items: List[Dict[str, Any]]) -> List[str]:
    return wf.merge_categories(AGENT_MARKETPLACE_CATEGORIES, items)


def get_agent_detail(db: Session, slug: str) -> Dict[str, Any]:
    if b := read_bundle(slug):
        return {
            **agent_metadata.bundle_public_meta(b),
            "system_prompt": b.get("system_prompt") or "", "welcome_message": b.get("welcome_message") or "",
            "suggested_questions": list(b.get("suggested_questions") or []), "bindings": agent_metadata.bindings_of(b),
        }
    sub = get_approved_submission(db, slug)
    if sub is None:
        raise ResourceNotFoundError("marketplace_agent", slug)
    return {
        **agent_metadata.submission_public_meta(sub),
        "system_prompt": sub.system_prompt or "", "welcome_message": sub.welcome_message or "",
        "suggested_questions": list(sub.suggested_questions or []),
        "bindings": agent_metadata.normalize_binding_lists(sub.bindings_snapshot),
    }

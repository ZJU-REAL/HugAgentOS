from __future__ import annotations

from features.marketplace import submission_workflow as wf
from features.marketplace.constants import AGENT_MARKETPLACE_CATEGORIES


def validate_category(category: str) -> str:
    return wf.validate_category(category, AGENT_MARKETPLACE_CATEGORIES)

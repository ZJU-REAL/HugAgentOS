"""skill submission data responsibilities."""
from __future__ import annotations

import re
from typing import Any, Dict

from core.capabilities.skills import installation as package_installation
from features.marketplace import constants, submission_workflow as wf
from features.marketplace.models import MarketplaceSubmission
from sqlalchemy.orm import Session

SECRETS_SECTION_HEADER = "## 🔑 凭据配置（由安装者提供）"


def strip_injected_secrets(skill_content: str) -> str:
    idx = skill_content.find(SECRETS_SECTION_HEADER)
    if idx < 0:
        return skill_content
    sep = skill_content.rfind("\n---", 0, idx)
    return skill_content[: sep if sep >= 0 else idx].rstrip() + "\n"


def existing_slugs(db: Session) -> set:
    return wf.existing_slugs(db, constants.MARKETPLACE_DIR, MarketplaceSubmission)


def derive_slug(db: Session, skill_id: str, owner_user_id: str) -> str:
    suffix = f"-{package_installation.owner_suffix(owner_user_id)}"
    base = skill_id[: -len(suffix)] if skill_id.endswith(suffix) else skill_id
    base = re.sub(r"[^a-z0-9_-]+", "-", base.lower()).strip("-") or "skill"
    return wf.unique_slug(base, existing_slugs(db))


def submission_to_dict(sub: MarketplaceSubmission, *, with_content: bool = False) -> Dict[str, Any]:
    data = {
        **wf.base_submission_dict(sub, "社区共享"),
        "skill_id": sub.skill_id, "display_name": sub.display_name,
        "user_intro": sub.user_intro or "", "file_count": len(sub.extra_files or {}),
    }
    if with_content:
        data["instructions"] = package_installation.strip_frontmatter(sub.skill_content or "")
        data["files"] = sorted((sub.extra_files or {}).keys())
    return data

from __future__ import annotations

import re
from typing import Any, Dict

from core.capabilities.skills import installation as package_installation
from features.marketplace import constants, submission_workflow as wf
from features.marketplace.models import MarketplaceSubmission
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, defer, with_expression
from sqlalchemy.sql.functions import GenericFunction
from sqlalchemy.types import Integer

SECRETS_SECTION_HEADER = "## 🔑 凭据配置（由安装者提供）"


class _json_key_count(GenericFunction):
    """Number of keys of a JSON object column (0 for anything else)."""

    type = Integer()
    inherit_cache = True


@compiles(_json_key_count)
def _key_count_sqlite(element, compiler, **kw):
    return f"(SELECT count(*) FROM json_each({compiler.process(element.clauses, **kw)}))"


@compiles(_json_key_count, "postgresql")
def _key_count_postgresql(element, compiler, **kw):
    column = compiler.process(element.clauses, **kw)
    return (
        f"(SELECT count(*) FROM jsonb_object_keys("
        f"CASE WHEN jsonb_typeof({column}) = 'object' THEN {column} ELSE '{{}}'::jsonb END))"
    )


def list_options() -> tuple:
    """Loader options for lists: they show how many files a package has, not its text and files."""
    return (
        defer(MarketplaceSubmission.skill_content),
        defer(MarketplaceSubmission.extra_files),
        with_expression(MarketplaceSubmission.listed_file_count, _json_key_count(MarketplaceSubmission.extra_files)),
    )


def strip_injected_secrets(skill_content: str) -> str:
    idx = skill_content.find(SECRETS_SECTION_HEADER)
    if idx < 0:
        return skill_content
    sep = skill_content.rfind("\n---", 0, idx)
    return skill_content[: sep if sep >= 0 else idx].rstrip() + "\n"


def derive_slug(db: Session, skill_id: str, owner_user_id: str) -> str:
    suffix = f"-{package_installation.owner_suffix(owner_user_id)}"
    base = skill_id[: -len(suffix)] if skill_id.endswith(suffix) else skill_id
    base = re.sub(r"[^a-z0-9_-]+", "-", base.lower()).strip("-") or "skill"
    taken = wf.existing_slugs(db, constants.MARKETPLACE_DIR, MarketplaceSubmission)
    return wf.unique_slug(base, taken)


def submission_to_dict(sub: MarketplaceSubmission, *, with_content: bool = False) -> Dict[str, Any]:
    count = sub.listed_file_count
    data = {
        **wf.base_submission_dict(sub, "社区共享"),
        "skill_id": sub.skill_id, "display_name": sub.display_name,
        "user_intro": sub.user_intro or "", "file_count": len(sub.extra_files or {}) if count is None else count,
    }
    if with_content:
        data["instructions"] = package_installation.strip_frontmatter(sub.skill_content or "")
        data["files"] = sorted((sub.extra_files or {}).keys())
    return data

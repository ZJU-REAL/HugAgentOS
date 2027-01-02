from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from core.capabilities.constants import SKILL_MD_NAME
from core.capabilities.skills.skill_spec import split_frontmatter
from features.marketplace import constants, submission_workflow as wf
from features.marketplace.constants import MANIFEST_NAME, MARKETPLACE_CATEGORIES, REQUIRED_SECRETS_SNAPSHOT
from features.marketplace.models import MarketplaceSubmission
from sqlalchemy.orm import Session, defer


def _skill_meta(
    *, slug: Any, entry_name: Any, display_name: Any, summary: str, category: str, tags: Any,
    version: str, author: str, source: str, deletable: bool, icon_url: str = "", source_url: str = "",
    downloads: int = 0, stars: int = 0, featured: bool = False, requires_api_key: bool = False,
    required_secrets: Optional[List[Any]] = None, builtin: bool = False,
) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "slug": slug, "entry_name": entry_name, "display_name": display_name or slug, "summary": summary or "",
        "category": category, "tags": list(tags or []), "version": version or "1.0.0", "author": author,
        "icon_url": icon_url, "source": source, "source_url": source_url, "downloads": downloads, "stars": stars,
        "featured": featured, "requires_api_key": requires_api_key,
        "required_secrets": list(required_secrets or []), "deletable": deletable,
    }
    if builtin:
        data["builtin"] = True
    return data


def read_manifest(slug: str) -> Optional[Dict[str, Any]]:
    return wf.read_json_bundle(constants.MARKETPLACE_DIR, slug, MANIFEST_NAME, "entry_name", "marketplace manifest")


def market_skill_requires_secrets(slug: str) -> bool:
    m = read_manifest(slug)
    return bool(m and (m.get("requires_api_key") or m.get("required_secrets")))


def public_meta(m: Dict[str, Any]) -> Dict[str, Any]:
    return _skill_meta(
        slug=m.get("slug"), entry_name=m.get("entry_name"), display_name=m.get("display_name"),
        summary=m.get("summary") or "", category=m.get("category") or "其他", tags=m.get("tags"),
        version=m.get("version") or "1.0.0", author=m.get("author") or "skillhub",
        icon_url=m.get("icon_url") or "", source=m.get("source") or "skillhub",
        source_url=m.get("source_url") or "", downloads=int(m.get("downloads") or 0),
        stars=int(m.get("stars") or 0), featured=bool(m.get("featured")),
        requires_api_key=bool(m.get("requires_api_key")), required_secrets=m.get("required_secrets"), deletable=False,
    )


def listed_submissions(db: Session) -> List[Dict[str, Any]]:
    """Every approved package's listing, without reading its text and files."""
    rows = (
        db.query(MarketplaceSubmission, MarketplaceSubmission.extra_files[REQUIRED_SECRETS_SNAPSHOT])
        .options(defer(MarketplaceSubmission.skill_content), defer(MarketplaceSubmission.extra_files))
        .filter(MarketplaceSubmission.status == "approved")
        .order_by(MarketplaceSubmission.created_at.desc())
        .all()
    )
    return [_submission_meta(sub, _parse_required_secrets(snapshot)) for sub, snapshot in rows]


def submission_public_meta(sub: MarketplaceSubmission) -> Dict[str, Any]:
    return _submission_meta(sub, submission_required_secrets(sub))


def _submission_meta(sub: MarketplaceSubmission, required_secrets: List[Dict[str, Any]]) -> Dict[str, Any]:
    return _skill_meta(
        slug=sub.slug, entry_name=sub.slug, display_name=sub.display_name, summary=sub.summary or "",
        category=sub.category or "社区共享", tags=sub.tags, version=sub.version or "1.0.0",
        author=sub.submitter_name or sub.owner_user_id, source="community",
        required_secrets=required_secrets, deletable=True,
    )


def default_skill_public_meta(slug: str) -> Optional[Dict[str, Any]]:
    cfg = constants.DEFAULT_SKILL_MARKET.get(slug)
    md = constants.DEFAULT_SKILLS_DIR / slug / SKILL_MD_NAME
    if cfg is None or not md.is_file():
        return None
    try:
        fm, _ = split_frontmatter(md.read_text(encoding="utf-8", errors="ignore"))
    except Exception:  # noqa: BLE001
        fm = {}
    name = str(fm.get("name") or slug).strip()
    tags = fm.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    return _skill_meta(
        slug=slug, entry_name=name, display_name=str(fm.get("display_name") or name).strip(),
        summary=cfg["summary"], category=cfg["category"], tags=tags,
        version=str(fm.get("version") or "1.0.0"), author="内置", source="builtin", deletable=False, builtin=True,
    )


def validate_category(category: str) -> str:
    return wf.validate_category(category, MARKETPLACE_CATEGORIES)


def get_approved_submission(db: Session, slug: str) -> Optional[MarketplaceSubmission]:
    return wf.get_approved_submission(db, MarketplaceSubmission, slug)


def submission_required_secrets(sub: MarketplaceSubmission) -> List[Dict[str, Any]]:
    return _parse_required_secrets((sub.extra_files or {}).get(REQUIRED_SECRETS_SNAPSHOT))


def _parse_required_secrets(raw: Any) -> List[Dict[str, Any]]:
    if not raw:
        return []
    try:
        fields = json.loads(raw)
        return fields if isinstance(fields, list) else []
    except (TypeError, ValueError):
        return []

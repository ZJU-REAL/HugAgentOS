"""Skill marketplace catalog: listing, categories, detail and installed-state annotation."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from core.capabilities.constants import KIND_SKILL, SKILL_MD_NAME
from core.capabilities.skills import installation as package_installation
from core.db.models import AdminSkill
from core.infra.exceptions import ResourceNotFoundError
from features.marketplace import constants, skill_metadata, submission_workflow as wf
from features.marketplace.constants import MANIFEST_NAME, MARKETPLACE_CATEGORIES, REQUIRED_SECRETS_SNAPSHOT
from sqlalchemy.orm import Session


def list_marketplace_skills(
    db: Optional[Session] = None, *, include_disabled: bool = False, viewer_user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    if constants.MARKETPLACE_DIR.is_dir():
        for child in sorted(constants.MARKETPLACE_DIR.iterdir()):
            if child.is_dir() and (m := skill_metadata.read_manifest(child.name)):
                items.append(skill_metadata.public_meta(m))
    items.sort(key=lambda x: (0 if x["featured"] else 1, -x["downloads"], x["slug"]))
    items = skill_metadata.default_skill_metas() + items
    if db is not None:
        items.extend(skill_metadata.submission_public_meta(s) for s in skill_metadata.approved_submissions(db))
        from features.marketplace import edition as ml
        items = ml.annotate_and_filter(db, KIND_SKILL, items, id_key="slug", include_disabled=include_disabled, viewer_user_id=viewer_user_id)
    return items


def set_marketplace_skill_enabled(db: Session, slug: str, enabled: bool, *, updated_by: Optional[str] = None) -> Dict[str, Any]:
    from features.marketplace import edition as ml
    return ml.set_listing_enabled(db, KIND_SKILL, slug, enabled, updated_by=updated_by)


def categories_from_items(items: List[Dict[str, Any]]) -> List[str]:
    return wf.merge_categories(MARKETPLACE_CATEGORIES, items)


def list_categories(db: Optional[Session] = None, *, include_disabled: bool = False, viewer_user_id: Optional[str] = None) -> List[str]:
    return categories_from_items(list_marketplace_skills(db, include_disabled=include_disabled, viewer_user_id=viewer_user_id))


def _dir_detail(pkg_dir: Path, data: Dict[str, Any], *, skip_manifest: bool = False) -> Dict[str, Any]:
    files = []
    for p in sorted(pkg_dir.rglob("*")):
        if not p.is_file() or (skip_manifest and p.name == MANIFEST_NAME):
            continue
        rel = p.relative_to(pkg_dir).as_posix()
        if rel != SKILL_MD_NAME:
            files.append({"path": rel, "size": p.stat().st_size})
    skill_md = pkg_dir / SKILL_MD_NAME
    data["files"] = files
    data["instructions"] = package_installation.strip_frontmatter(skill_md.read_text(encoding="utf-8", errors="ignore")) if skill_md.is_file() else ""
    return data


def get_marketplace_skill(slug: str, db: Optional[Session] = None) -> Dict[str, Any]:
    if slug in constants.DEFAULT_SKILL_MARKET:
        meta = skill_metadata.default_skill_public_meta(slug)
        if meta is None:
            raise ResourceNotFoundError("marketplace_skill", slug)
        return _dir_detail(constants.DEFAULT_SKILLS_DIR / slug, meta)
    if m := skill_metadata.read_manifest(slug):
        return _dir_detail(constants.MARKETPLACE_DIR / slug, skill_metadata.public_meta(m), skip_manifest=True)
    sub = skill_metadata.get_approved_submission(db, slug) if db is not None else None
    if sub is None:
        raise ResourceNotFoundError("marketplace_skill", slug)
    data = skill_metadata.submission_public_meta(sub)
    data["files"] = [
        {"path": rel, "size": len(str(c).encode("utf-8"))}
        for rel, c in sorted((sub.extra_files or {}).items()) if rel != REQUIRED_SECRETS_SNAPSHOT
    ]
    data["instructions"] = package_installation.strip_frontmatter(sub.skill_content or "")
    return data


def _owner_skill_filter(q, owner_user_id: Optional[str]):
    return q.filter(AdminSkill.owner_user_id.is_(None)) if owner_user_id is None else q.filter(AdminSkill.owner_user_id == owner_user_id)


def is_installed(db: Session, slug: str, owner_user_id: Optional[str]) -> bool:
    if slug in constants.DEFAULT_SKILL_MARKET:
        return True
    m = skill_metadata.read_manifest(slug)
    if not m:
        if skill_metadata.get_approved_submission(db, slug) is None:
            return False
        entry_name = slug
    else:
        entry_name = m["entry_name"]
    install_id = package_installation.compute_install_id(entry_name, owner_user_id)
    return _owner_skill_filter(db.query(AdminSkill).filter(AdminSkill.skill_id == install_id), owner_user_id).first() is not None


def annotate_installed(items: List[Dict[str, Any]], db: Session, owner_user_id: Optional[str]) -> List[Dict[str, Any]]:
    if not items:
        return items
    install_ids = {it["slug"]: package_installation.compute_install_id(it["entry_name"], owner_user_id) for it in items}
    q = _owner_skill_filter(db.query(AdminSkill.skill_id, AdminSkill.dep_status), owner_user_id)
    status_map = {sid: dep for sid, dep in q.filter(AdminSkill.skill_id.in_(list(install_ids.values()))).all()}
    rejected_ids = [sid for sid, dep in status_map.items() if dep == "rejected"]
    reason_map: Dict[str, Optional[str]] = {}
    if rejected_ids:
        from core.capabilities.skills.deps.requests import get_reject_reason
        reason_map = {sid: get_reject_reason(db, sid) for sid in rejected_ids}
    for it in items:
        if it.get("builtin"):
            it["installed"], it["dep_status"], it["dep_reason"] = True, "ready", None
            continue
        iid = install_ids[it["slug"]]
        it["installed"] = iid in status_map
        it["dep_status"] = status_map.get(iid) if iid in status_map else None
        it["dep_reason"] = reason_map.get(iid)
    return items

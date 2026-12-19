"""skill installation responsibilities."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from core.capabilities.constants import SKILL_MD_NAME
from core.capabilities.skills import installation as package_installation
from core.capabilities.skills.binary_files import is_binary_value, pack_directory
from core.capabilities.skills.deps.detector import detect_dependencies
from core.capabilities.skills.registry import load_skill_metadata_from_str
from core.capabilities.skills.store import write as skill_store
from core.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.ontology.build_validator import ensure_ontology_build_valid
from features.marketplace import constants, skill_metadata
from features.marketplace.constants import MANIFEST_NAME, REQUIRED_SECRETS_SNAPSHOT
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def load_package_files(pkg_dir: Path) -> Tuple[str, Dict[str, str]]:
    skill_md = pkg_dir / SKILL_MD_NAME
    if not skill_md.is_file():
        raise BadRequestError(message="市场技能包缺少 SKILL.md")
    return skill_md.read_text(encoding="utf-8"), pack_directory(pkg_dir, skip_names={MANIFEST_NAME, SKILL_MD_NAME})


def install_skill_package(
    db: Session, slug: str, *, manifest: Dict[str, Any], skill_content: str,
    extra_files: Dict[str, str], owner_user_id: Optional[str], secrets: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    entry_name = str(manifest["entry_name"]).strip()
    install_id = package_installation.compute_install_id(entry_name, owner_user_id)
    skill_content = package_installation.rewrite_frontmatter_name(skill_content, install_id)
    required_secrets = list(manifest.get("required_secrets") or [])
    if required_secrets:
        skill_content = package_installation.inject_secrets(skill_content, extra_files, required_secrets, secrets or {})
    try:
        meta = load_skill_metadata_from_str(skill_content, install_id)
    except Exception as exc:  # noqa: BLE001
        raise BadRequestError(message=f"市场技能 SKILL.md 不合法：{exc}")

    dependencies = detect_dependencies({fn: c for fn, c in extra_files.items() if not is_binary_value(c)})
    display_name = manifest.get("display_name") or meta.name or install_id
    description = meta.description or manifest.get("summary") or ""
    tags = list(manifest.get("tags") or meta.tags or [])
    version = manifest.get("version") or meta.version or "1.0.0"
    allowed_tools = list(meta.allowed_tools or [])

    ensure_ontology_build_valid(
        db, asset_type="skill", name=display_name or install_id, description=description,
        instructions=skill_content, tool_names=allowed_tools, ontology_tags=list(tags),
    )
    _row, action = skill_store.put(
        db, install_id, owner=owner_user_id,
        fields={
            "skill_content": skill_content, "display_name": display_name, "description": description,
            "user_intro": build_user_intro(manifest) or None, "version": version, "tags": tags,
            "allowed_tools": allowed_tools, "extra_files": extra_files, "dependencies": dependencies, "is_enabled": True,
        },
    )
    db.commit()
    try:
        from core.capabilities.skills.icons import get_skill_icon, preset_for_category, set_skill_icon
        if not get_skill_icon(db, install_id):
            set_skill_icon(db, install_id, preset_for_category(manifest.get("category")))
    except Exception as exc:  # noqa: BLE001
        logger.debug("marketplace set default icon failed: %s", exc)
    skill_store.changed()
    logger.info("marketplace_skill_%s: slug=%s id=%s owner=%s files=%d", action, slug, install_id, owner_user_id or "global", len(extra_files))
    return {
        "id": install_id, "slug": slug, "owner": "self" if owner_user_id else "global",
        "action": action, "dependencies": dependencies, "dep_pending": False,
        "message": "技能已安装" if action == "installed" else "技能已更新",
    }


def install_marketplace_skill(
    db: Session, slug: str, *, owner_user_id: Optional[str], secrets: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    if slug in constants.DEFAULT_SKILL_MARKET:
        raise BadRequestError(message="内置技能已全局可用，无需安装")
    if m := skill_metadata.read_manifest(slug):
        skill_content, extra_files = load_package_files(constants.MARKETPLACE_DIR / slug)
    else:
        sub = skill_metadata.get_approved_submission(db, slug)
        if sub is None:
            raise ResourceNotFoundError("marketplace_skill", slug)
        m = {
            "slug": sub.slug, "entry_name": sub.slug, "display_name": sub.display_name,
            "summary": sub.summary or "", "user_intro": sub.user_intro or "",
            "category": sub.category or "社区共享", "tags": list(sub.tags or []),
            "version": sub.version or "1.0.0", "required_secrets": skill_metadata.submission_required_secrets(sub),
        }
        skill_content = sub.skill_content or ""
        extra_files = dict(sub.extra_files or {})
        extra_files.pop(REQUIRED_SECRETS_SNAPSHOT, None)
    return install_skill_package(db, slug, manifest=m, skill_content=skill_content, extra_files=extra_files, owner_user_id=owner_user_id, secrets=secrets)


def build_user_intro(m: Dict[str, Any]) -> str:
    return str(m.get("user_intro") or "").strip()

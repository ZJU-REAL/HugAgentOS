"""Version-aware sources for the existing skill marketplace API."""

from __future__ import annotations

from typing import Any, Dict, Optional

from core.capabilities.constants import SKILL_MD_NAME
from core.capabilities.skills.installation import compute_install_id as compute_install_id
from core.foundation.infra.exceptions import BadRequestError
import features.marketplace.skill_catalog as market_owner_skill_catalog
import features.marketplace.skill_installation as market_owner_skill_installation
from features.marketplace.constants import MANIFEST_NAME, REQUIRED_SECRETS_SNAPSHOT
import features.marketplace.versions.store as store
from sqlalchemy.orm import Session


def get_marketplace_skill(slug, db=None):
    native = market_owner_skill_catalog.get_marketplace_skill(slug, db)
    return store.detail(db, "skill", slug, native)


def install_marketplace_skill(
    db: Session,
    slug: str,
    *,
    owner_user_id: Optional[str],
    secrets: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Install a market skill as an ``AdminSkill`` (admin = global / user = private), returning a result dict."""
    current = market_owner_skill_catalog.get_marketplace_skill(slug, db)
    snapshot = store.active(db, "skill", slug)
    if not snapshot:
        return market_owner_skill_installation.install_marketplace_skill(
            db, slug, owner_user_id=owner_user_id, secrets=secrets
        )
    if current.get("builtin"):
        raise BadRequestError(message="内置技能已全局可用，无需安装")
    from core.capabilities.skills.binary_files import encode_upload

    files = store.decode(snapshot)
    manifest = store.detail(db, "skill", slug, current)
    skill_content = files[SKILL_MD_NAME].decode()
    extra_files = {
        n: encode_upload(n, v)
        for n, v in files.items()
        if n not in {SKILL_MD_NAME, MANIFEST_NAME, REQUIRED_SECRETS_SNAPSHOT}
    }
    return market_owner_skill_installation.install_skill_package(
        db,
        slug,
        manifest=manifest,
        skill_content=skill_content,
        extra_files=extra_files,
        owner_user_id=owner_user_id,
        secrets=secrets,
    )

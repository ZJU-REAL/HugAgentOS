"""Skill marketplace (user side) -- browse preset/community skills and install them as private skills."""

from __future__ import annotations

from typing import Dict

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.auth.capabilities import require_capability
from core.capabilities.constants import KIND_SKILL
from core.foundation.db.engine import get_db
from core.foundation.infra.responses import created_response
from fastapi import APIRouter, Depends
from features.marketplace import (
    edition as ml,
    skill_catalog as market_owner_skill_catalog,
    skill_submissions as market_owner_skill_submissions,
    skill_versions as mk,
)
from features.marketplace.api.market_common import register_user_market_routes, require_self_add
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/marketplace", tags=["Skill Marketplace"])


def _require_can_add_skill(user_id: str, db: Session) -> None:
    require_self_add(db, user_id, "can_add_skill", "管理员未开放自助添加技能功能")


def _require_can_install_market_skill(user_id: str, db: Session) -> None:
    require_capability(db, user_id, "can_install_market_skill", "管理员未开放从技能市场安装功能")


register_user_market_routes(
    router, kind=KIND_SKILL, collection_path="skills", item_label="技能", resource_name="marketplace_skill",
    list_items_fn=market_owner_skill_catalog.list_marketplace_skills,
    annotate_installed_fn=market_owner_skill_catalog.annotate_installed,
    categories_fn=market_owner_skill_catalog.categories_from_items,
    get_detail_fn=lambda db, slug: mk.get_marketplace_skill(slug, db),
    is_installed_fn=market_owner_skill_catalog.is_installed,
    submissions_module=market_owner_skill_submissions,
)


class InstallRequest(BaseModel):
    slug: str = Field(..., min_length=1, description="市场技能 slug")
    secrets: Dict[str, str] = Field(default_factory=dict, description="凭据键值（按 required_secrets 提供）")


@router.post("/install", status_code=201, summary="安装市场技能（私有）")
def install_skill(body: InstallRequest, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    uid = str(user.user_id)
    _require_can_install_market_skill(uid, db)
    ml.ensure_item_visible(db, KIND_SKILL, body.slug, uid, resource="marketplace_skill")
    return created_response(data=mk.install_marketplace_skill(db, body.slug, owner_user_id=uid, secrets=body.secrets))


class SubmitRequest(BaseModel):
    skill_id: str = Field(..., min_length=1, description="自己的私有技能 id")
    note: str = Field("", max_length=2000, description="给管理员的申请备注")
    category: str = Field(..., max_length=64, description="上架分类（必选，限固定 8 大分类）")
    summary: str = Field("", max_length=2000, description="市场展示摘要（留空取技能简介）")


@router.post("/submissions", status_code=201, summary="申请把私有技能上架市场")
def submit_skill(body: SubmitRequest, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    uid = str(user.user_id)
    _require_can_add_skill(uid, db)
    return created_response(data=market_owner_skill_submissions.submit_to_marketplace(
        db, body.skill_id, owner_user_id=uid, submitter_name=user.username or "",
        note=body.note, category=body.category, summary=body.summary,
    ))

"""Agent marketplace (user side) -- browse preset/community sub-agents and install them as private clones."""

from __future__ import annotations

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.auth.capabilities import require_capability
from core.capabilities.constants import KIND_AGENT
from core.foundation.db.engine import get_db
from core.foundation.infra.responses import created_response
from fastapi import APIRouter, Depends
from features.marketplace import (
    agent_catalog as market_owner_agent_catalog,
    agent_installation as market_owner_agent_installation,
    agent_submissions as market_owner_agent_submissions,
    agent_versions as am,
    edition as ml,
)
from features.marketplace.api.market_common import register_user_market_routes, require_self_add
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/agent-marketplace", tags=["Agent Marketplace"])


def _require_can_add_agent(user_id: str, db: Session) -> None:
    require_self_add(db, user_id, "can_add_agent", "管理员未开放自建子智能体功能")


def _require_can_install_market_agent(user_id: str, db: Session) -> None:
    require_capability(db, user_id, "can_install_market_agent", "管理员未开放从智能体市场安装功能")


register_user_market_routes(
    router, kind=KIND_AGENT, collection_path="agents", item_label="子智能体", resource_name="marketplace_agent",
    list_items_fn=market_owner_agent_catalog.list_marketplace_agents,
    annotate_installed_fn=market_owner_agent_installation.annotate_installed,
    categories_fn=market_owner_agent_catalog.categories_from_items,
    get_detail_fn=am.get_agent_detail,
    is_installed_fn=market_owner_agent_installation.is_installed,
    submissions_module=market_owner_agent_submissions,
)


class InstallRequest(BaseModel):
    slug: str = Field(..., min_length=1, description="市场子智能体 slug")


@router.post("/install", status_code=201, summary="安装市场子智能体（私有克隆）")
def install_agent(body: InstallRequest, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    uid = str(user.user_id)
    _require_can_install_market_agent(uid, db)
    ml.ensure_item_visible(db, KIND_AGENT, body.slug, uid, resource="marketplace_agent")
    return created_response(data=am.install_marketplace_agent(
        db, body.slug, owner_user_id=uid, operator_name=user.username or uid,
    ))


class SubmitRequest(BaseModel):
    agent_id: str = Field(..., min_length=1, description="自己的私有子智能体 id")
    note: str = Field("", max_length=2000, description="给管理员的申请备注")
    category: str = Field(..., max_length=64, description="上架分类（必选，限固定 9 大分类）")
    summary: str = Field("", max_length=2000, description="市场展示摘要（留空取子智能体简介）")


@router.post("/submissions", status_code=201, summary="申请把私有子智能体上架市场")
def submit_agent(body: SubmitRequest, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    uid = str(user.user_id)
    _require_can_add_agent(uid, db)
    return created_response(data=market_owner_agent_submissions.submit_to_marketplace(
        db, body.agent_id, owner_user_id=uid, submitter_name=user.username or "",
        note=body.note, category=body.category, summary=body.summary,
    ))

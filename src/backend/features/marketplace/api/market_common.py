"""Shared route registration for user-facing skill & agent marketplaces (CE-safe)."""

from __future__ import annotations

from typing import Any, Callable

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.auth.capabilities import resolve_user_capabilities
from core.foundation.db.engine import get_db
from core.foundation.infra.exceptions import AccessDeniedError
from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Depends
from features.marketplace import edition as ml
from sqlalchemy.orm import Session


def require_self_add(db: Session, user_id: str, cap_key: str, message: str) -> None:
    if not resolve_user_capabilities(db, user_id).get(cap_key, False):
        raise AccessDeniedError(message=message, reason=f"{cap_key}_disabled")


def register_user_market_routes(
    router: APIRouter, *, kind: str, collection_path: str, item_label: str, resource_name: str,
    list_items_fn: Callable[..., Any], annotate_installed_fn: Callable[..., Any],
    categories_fn: Callable[[Any], Any], get_detail_fn: Callable[[Session, str], dict],
    is_installed_fn: Callable[..., bool], submissions_module: Any,
) -> None:
    @router.get(f"/{collection_path}", summary=f"{item_label}市场列表")
    def list_items(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
        uid = str(user.user_id)
        items = annotate_installed_fn(list_items_fn(db, viewer_user_id=uid), db, owner_user_id=uid)
        return success_response(data={"items": items, "categories": categories_fn(items)})

    @router.get(f"/{collection_path}/{{slug}}", summary=f"{item_label}市场详情")
    def get_item(slug: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
        uid = str(user.user_id)
        ml.ensure_item_visible(db, kind, slug, uid, resource=resource_name)
        data = get_detail_fn(db, slug)
        data["installed"] = is_installed_fn(db, slug, owner_user_id=uid)
        return success_response(data=data)

    @router.get("/submissions", summary="我的上架申请列表")
    def list_my_submissions(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
        return success_response(data={"items": submissions_module.list_my_submissions(db, str(user.user_id))})

    @router.delete("/submissions/{submission_id}", summary="撤回上架申请")
    def withdraw_submission(submission_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
        submissions_module.withdraw_submission(db, submission_id, owner_user_id=str(user.user_id))
        return success_response(data={"id": submission_id, "message": "申请已撤回"})

"""Account approval preferences and dispatch-scoped runtime resolution."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any, Optional

import core.foundation.db.engine as db_engine
from core.foundation.db.models import UserShadow
from core.workspace.sandbox.constants import (
    APPROVAL_ASK,
    APPROVAL_AUTO,
    APPROVAL_FULL,
    APPROVAL_MODES,
)
from core.workspace.sandbox.permissions.tickets import PermissionEnforcementError

logger = logging.getLogger(__name__)


def normalize_approval_mode(raw: Any) -> str:
    """Coerce a stored or user-supplied preset name onto the known vocabulary."""
    mode = str(raw or "").strip().lower()
    return mode if mode in APPROVAL_MODES else APPROVAL_ASK


def resolve_approval_mode(explicit: Any, *, user_id: Optional[str]) -> str:
    """本次运行的权限档：调用方显式给了就用它，否则回落到用户自己存的那一档。

    子智能体、计划步骤、后台作业等入口都该走这里；靠各处自己透传，漏一个就等于
    悄悄退回「逐项确认」。
    """
    if explicit is not None:
        return normalize_approval_mode(explicit)
    if not user_id:
        return APPROVAL_ASK
    try:
        # The preset itself: the full settings would also work out the memory switches.
        with db_engine.SessionLocal() as db:
            row = db.query(UserShadow.extra_data).filter(UserShadow.user_id == str(user_id)).first()
            stored = (row.extra_data or {}).get("tool_approval_mode") if row is not None else None
    except Exception:  # noqa: BLE001 - 读不到就按最保守的一档
        logger.warning("[tool-permission] 权限档读取失败，本次按逐项确认处理", exc_info=True)
        return APPROVAL_ASK
    return normalize_approval_mode(stored)


def preset_answers(mode: str, *, dangerous: bool) -> bool:
    """Whether the preset itself approves, without asking anyone."""
    if mode == APPROVAL_FULL:
        return True
    return mode == APPROVAL_AUTO and not dangerous


def resolve_runtime(runtime, current_mode):
    """One immutable dispatch policy (blocking); a failed read is an error, never a prompt.

    ``current_mode`` answers the account's live preset for the run's chat.
    """
    if not runtime.account_approver or runtime.default_allow:
        return runtime
    try:
        mode = current_mode()
    except Exception as exc:
        raise PermissionEnforcementError("暂时无法读取执行权限，请稍后重试") from exc
    if mode is None:
        raise PermissionEnforcementError("当前会话的权限归属已失效")
    return replace(runtime, approval_mode=mode)

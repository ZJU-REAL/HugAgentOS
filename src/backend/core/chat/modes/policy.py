"""Per-user chat-mode policy: the default mode and whether the user may switch away from it.

Two permission values decide it (see ``core.foundation.auth.capabilities``):

- ``default_chat_mode``: the mode slug a user starts in, set per person, role or team;
  unset everywhere → 标准模式.
- ``can_switch_chat_mode``: when off, the composer's mode menu is locked and every turn
  runs in the default mode, whatever the request carries. The server enforces it here;
  the composer lock is only the visible half.

The effective default is always a mode the user can actually run: a slug that no longer
exists or is disabled, or 智能路由 without router access, degrades to 标准模式, so a
locked user is never stuck on a mode that silently falls back every turn.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

from core.chat.constants import SLUG_AUTO, SLUG_STANDARD
from core.chat.modes.service import ChatModeService
from core.foundation.auth import capabilities
from core.foundation.config.store import intent_router_options as router_options
from core.foundation.db.models.chat_mode import ChatMode
from core.foundation.infra.exceptions import BadRequestError
from core.foundation.infra.logging import get_logger
from sqlalchemy.orm import Session

logger = get_logger(__name__)

SWITCH_FLAG = "can_switch_chat_mode"


@dataclass(frozen=True)
class ModePolicy:
    default_slug: str
    can_switch: bool


def validate_default_mode(db: Session, slug: Optional[str]) -> Optional[str]:
    """Admin-side check of a default mode before it is stored; ``None``/empty clears it.

    Accepts an enabled official mode or 智能路由. Private modes belong to one person and
    cannot be anybody's assigned default.
    """
    value = (slug or "").strip()
    if not value:
        return None
    if value == SLUG_AUTO:
        return value
    exists = (
        db.query(ChatMode.id)
        .filter(
            ChatMode.slug == value,
            ChatMode.owner_user_id.is_(None),
            ChatMode.deleted_at.is_(None),
            ChatMode.enabled.is_(True),
        )
        .first()
    )
    if exists is None:
        raise BadRequestError(message=f"默认模式不存在或已停用：{value}")
    return value


def _router_usable(caps: Dict[str, Any]) -> bool:
    return (
        bool(caps.get("can_use_intent_router")) and router_options.intent_router_options().enabled
    )


def effective_default_slug(db: Session, user_id: str, caps: Dict[str, Any]) -> str:
    """The configured default when the user can run it, else 标准模式."""
    wanted = str(caps.get("default_chat_mode") or "").strip()
    if not wanted or wanted == SLUG_STANDARD:
        return SLUG_STANDARD
    if wanted == SLUG_AUTO:
        return wanted if _router_usable(caps) else SLUG_STANDARD
    visible = {
        row.slug for row in ChatModeService(db).list_for_user(user_id) if row.owner_user_id is None
    }
    return wanted if wanted in visible else SLUG_STANDARD


def policy_for(db: Session, user_id: str, caps: Optional[Dict[str, Any]] = None) -> ModePolicy:
    if caps is None:
        caps = capabilities.resolve_user_capabilities(db, str(user_id))
    return ModePolicy(
        default_slug=effective_default_slug(db, str(user_id), caps),
        can_switch=bool(caps.get(SWITCH_FLAG, True)),
    )


def apply_mode_policy(db: Session, request: Any, user_id: str) -> Optional[Dict[str, Any]]:
    """Hold a user without ``can_switch_chat_mode`` to their default mode.

    Rewrites ``request.mode_slug`` in place before the context, the persisted user
    message and the run payload are built from it, so resume and rerun see the same
    mode. Users who may switch keep whatever they sent.

    Returns the user's capabilities for the rest of admission, None when they could not be read.
    """
    try:
        caps = capabilities.resolve_user_capabilities(db, str(user_id))
        policy = policy_for(db, user_id, caps)
    except Exception:  # noqa: BLE001 — a lookup failure must not block the chat
        logger.warning("[chat_mode] mode policy lookup failed user=%s", user_id, exc_info=True)
        return None
    if policy.can_switch:
        return caps
    requested = str(getattr(request, "mode_slug", None) or "").strip()
    if requested != policy.default_slug:
        logger.info(
            "[chat_mode] user=%s may not switch modes; %s → %s",
            user_id,
            requested or "(none)",
            policy.default_slug,
        )
    request.mode_slug = policy.default_slug
    return caps

"""Capability-flag resolution with edition-provided default layers.

Resolution chain: personal explicit -> role union -> team default -> system default
(or authoritative layer alone when ``AUTHORITATIVE_LAYER_KEY`` is set).
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, Optional

from core.auth.constants import (
    ALL_APPS,
    AUTHORITATIVE_LAYER_KEY,
    BOOL_CAPABILITY_DEFAULTS,
    DEFAULT_CHAT_MODE_KEY,
    MARKET_INSTALL_FLAG,
    MAX_UPLOAD_LIMIT_MB,
    OWN_FLAG,
    PAGE_ADMIN_FLAGS,
    UPLOAD_LIMIT_KEYS,
)
from core.config.settings import settings
from sqlalchemy.orm import Session

DEFAULT_MODE_PRECEDENCE: tuple[str, ...] = ("auto", "standard", "turbo")
_MODE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def can_manage_owned(caps: Dict[str, Any], kind: str) -> bool:
    """Either bit of ``kind`` lets the user manage what they already own."""
    return bool(caps.get(OWN_FLAG[kind]) or caps.get(MARKET_INSTALL_FLAG[kind]))


def require_capability(db: Session, user_id: str, flag: str, message: str) -> None:
    """Raise AccessDeniedError (reason ``<flag>_disabled``) unless the user holds ``flag``."""
    from core.infra.exceptions import AccessDeniedError

    if not resolve_user_capabilities(db, str(user_id)).get(flag):
        raise AccessDeniedError(message=message, reason=f"{flag}_disabled")


def normalize_upload_limit(value: Any) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_UPLOAD_LIMIT_MB:
        return value
    return None


def upload_limits_of(payload: Optional[Dict[str, Any]]) -> Dict[str, int]:
    return {k: v for k in UPLOAD_LIMIT_KEYS if (v := normalize_upload_limit((payload or {}).get(k))) is not None}


def merge_upload_limits(values: Any) -> Optional[int]:
    configured = [v for v in (normalize_upload_limit(x) for x in values) if v is not None]
    return None if not configured else (0 if 0 in configured else max(configured))


def normalize_default_mode(value: Any) -> Optional[str]:
    if isinstance(value, str) and _MODE_SLUG_RE.match(value.strip()):
        return value.strip()
    return None


def default_mode_of(payload: Optional[Dict[str, Any]]) -> Dict[str, str]:
    value = normalize_default_mode((payload or {}).get(DEFAULT_CHAT_MODE_KEY))
    return {DEFAULT_CHAT_MODE_KEY: value} if value else {}


def merge_default_modes(values: Any) -> Optional[str]:
    configured = sorted({v for v in (normalize_default_mode(x) for x in values) if v})
    if not configured:
        return None
    rank = {slug: i for i, slug in enumerate(DEFAULT_MODE_PRECEDENCE)}
    return min(configured, key=lambda slug: (rank.get(slug, len(rank)), slug))


def strip_layer_markers(layer: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {k: v for k, v in layer.items() if k != AUTHORITATIVE_LAYER_KEY} if isinstance(layer, dict) else {}


def is_authoritative_layer(layer: Optional[Dict[str, Any]]) -> bool:
    return isinstance(layer, dict) and bool(layer.get(AUTHORITATIVE_LAYER_KEY))


def page_admin_flags(meta: Optional[Dict[str, Any]], caps: Dict[str, Any]) -> Dict[str, bool]:
    is_super = (meta or {}).get("role") == "super_admin"
    return {flag: bool(is_super or caps.get(flag)) for flag in PAGE_ADMIN_FLAGS}


def resolve_capabilities(meta: Optional[Dict[str, Any]], *default_layers: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute effective capability flags from personal metadata + priority-ordered default layers."""
    meta = meta if isinstance(meta, dict) else {}
    layers = [d if isinstance(d, dict) else {} for d in default_layers]

    if (authoritative := next((layer for layer in layers if is_authoritative_layer(layer)), None)) is not None:
        apps = authoritative.get("allowed_apps")
        return {
            **{key: bool(authoritative.get(key, False)) for key in BOOL_CAPABILITY_DEFAULTS},
            **{key: normalize_upload_limit(authoritative.get(key)) or None for key in UPLOAD_LIMIT_KEYS},
            DEFAULT_CHAT_MODE_KEY: normalize_default_mode(authoritative.get(DEFAULT_CHAT_MODE_KEY)),
            "allowed_apps": [str(x) for x in apps] if isinstance(apps, list) else None,
        }

    result: Dict[str, Any] = {}
    for key, sys_default in BOOL_CAPABILITY_DEFAULTS.items():
        if isinstance(personal := meta.get(key), bool):
            result[key] = personal
        else:
            result[key] = next((bool(layer[key]) for layer in layers if key in layer), sys_default)

    all_layers = (meta, *layers)
    for key in UPLOAD_LIMIT_KEYS:
        stored = next((v for v in map(upload_limits_of, all_layers) if key in v), {})
        result[key] = stored.get(key) or None
    result[DEFAULT_CHAT_MODE_KEY] = next(
        (v[DEFAULT_CHAT_MODE_KEY] for v in map(default_mode_of, all_layers) if v), None
    )

    raw_apps = meta.get("allowed_apps")
    if raw_apps == ALL_APPS:
        result["allowed_apps"] = None
    elif isinstance(raw_apps, list):
        result["allowed_apps"] = [str(x) for x in raw_apps]
    else:
        result["allowed_apps"] = next(
            (list(layer["allowed_apps"]) for layer in layers if isinstance(layer.get("allowed_apps"), list)), None
        )
    return result


def user_has_capability(db: Session, user_id: str, flag: str) -> bool:
    if not user_id or (settings.edition.edition == "ce" and flag == "can_create_public_kb"):
        return False
    from core.db.models import UserShadow

    shadow = db.get(UserShadow, user_id)
    return bool(shadow) and meta_has_capability(db, user_id, shadow.extra_data, flag)


def meta_has_capability(db: Session, user_id: str, meta: Any, flag: str) -> bool:
    if settings.edition.edition == "ce" and flag == "can_create_public_kb":
        return False
    meta = meta if isinstance(meta, dict) else {}
    if meta.get("role") == "super_admin":
        return True
    from core.auth.edition import default_capability_layers_for_user

    return bool(resolve_capabilities(meta, *default_capability_layers_for_user(db, user_id)).get(flag))


def resolve_user_capabilities(db: Session, user_id: str) -> Dict[str, Any]:
    return _resolve_user_meta_and_capabilities(db, user_id)[1]


def _resolve_user_meta_and_capabilities(db: Session, user_id: str) -> tuple[Dict[str, Any], Dict[str, Any]]:
    from core.auth.edition import default_capability_layers_for_user
    from core.db.models import UserShadow

    # By primary key: a route that already loaded this user pays no second read.
    shadow = db.get(UserShadow, user_id)
    meta = dict(shadow.extra_data) if (shadow and isinstance(shadow.extra_data, dict)) else {}
    caps = resolve_capabilities(meta, *default_capability_layers_for_user(db, user_id))
    if settings.edition.edition == "ce":
        caps["can_create_public_kb"] = False
    return meta, caps


def account_capability_payload(db: Session, user_id: str) -> Dict[str, Any]:
    from personal_agent import access as personal_agent_access

    meta, caps = _resolve_user_meta_and_capabilities(db, user_id)
    return {
        "allowed_apps": caps.get("allowed_apps"),
        **{k: bool(caps.get(k)) for k in BOOL_CAPABILITY_DEFAULTS if k not in PAGE_ADMIN_FLAGS},
        **upload_limit_payload(caps),
        "can_use_personal_agent": personal_agent_access.visible(meta, caps),
        **page_admin_flags(meta, caps),
    }


def upload_limit_payload(caps: Dict[str, Any]) -> Dict[str, Optional[int]]:
    return {key: caps.get(key) for key in UPLOAD_LIMIT_KEYS}


def resolve_storage_limits(db: Session, user_id: str) -> Dict[str, Optional[int]]:
    if not user_id:
        return {key: None for key in UPLOAD_LIMIT_KEYS}
    meta, caps = _resolve_user_meta_and_capabilities(db, str(user_id))
    unlimited = meta.get("role") == "super_admin"
    return {key: None if unlimited else caps.get(key) for key in UPLOAD_LIMIT_KEYS}


def _too_large(detail: str):
    from fastapi import HTTPException

    return HTTPException(status_code=413, detail=detail)


def enforce_upload_limit(db: Session, user_id: str, key: str, size_bytes: int, label: str) -> None:
    limit_mb = resolve_storage_limits(db, user_id)[key]
    if limit_mb and size_bytes > limit_mb * 1024 * 1024:
        raise _too_large(f"文件过大：{label}单个文件上传上限为 {limit_mb} MB")


def user_file_limit_bytes(db: Session, user_id: str) -> Optional[int]:
    limit_mb = resolve_storage_limits(db, user_id)["my_space_upload_limit_mb"]
    return limit_mb * 1024 * 1024 if limit_mb else None


def _mb(size_bytes: int) -> str:
    return f"{size_bytes / (1024 * 1024):.1f}".rstrip("0").rstrip(".")


def enforce_quota(
    db: Session, user_id: str, key: str, used_bytes: Callable[[], int], incoming: int, label: str
) -> None:
    if incoming <= 0:
        return
    quota_mb = resolve_storage_limits(db, user_id)[key]
    if not quota_mb:
        return
    used = used_bytes()
    if used + incoming > quota_mb * 1024 * 1024:
        raise _too_large(f"存储空间不足：{label}总容量上限为 {quota_mb} MB，已用 {_mb(used)} MB")

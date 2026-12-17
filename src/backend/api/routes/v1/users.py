"""User management API routes (v1)."""

import logging
import re
import time
import uuid
from typing import Optional

from core.auth.backend import UserContext, get_current_user
from core.config.settings import settings
from core.db.engine import get_db
from core.db.repository import UserRepository
from core.infra.exceptions import AccessDeniedError, ResourceNotFoundError, ValidationError
from core.infra.responses import success_response
from core.files.storage import get_storage
from fastapi import APIRouter, Depends, File, HTTPException, Path, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from core.config.environment import deployment_environment

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["Users"])

# ── Avatar upload-related constants ──────────────────────────────────────
_AVATAR_MAX_BYTES = 2 * 1024 * 1024  # 2 MB
_AVATAR_MIME_TO_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
}
# Allowlist matching rules for setting a "known URL" (default avatar / default fallback)
_AVATAR_URL_DEFAULT_PATTERNS = (
    re.compile(r"^/icons/avatar/avatar-[1-8]\.png$"),
    re.compile(r"^/home/default-avatar\.svg$"),
)
# Past/future raw endpoint path, used to recognize an "uploaded avatar" when writing back
_AVATAR_RAW_PREFIX = "/v1/users/"
_AVATAR_RAW_SUFFIX = "/avatar/raw"


def _build_avatar_raw_url(user_id: str) -> str:
    """Build the access URL for an uploaded avatar, with a timestamp for browser cache busting."""
    return f"{_AVATAR_RAW_PREFIX}{user_id}{_AVATAR_RAW_SUFFIX}?v={int(time.time())}"


def _delete_old_avatar_storage(meta: dict) -> None:
    """Delete the old avatar storage file recorded in metadata; on failure only log, never raise."""
    old_key = meta.get("avatar_storage_key")
    if not old_key:
        return
    try:
        get_storage().delete(old_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("avatar_old_delete_failed", storage_key=old_key, error=str(exc))


# Request/Response Models


@router.get("/me", summary="获取当前用户资料")
def get_current_user_info(
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)
):
    """获取当前登录用户的账号、个人资料与生效权限（allowed_apps、can_* 权限位等，与 /v1/auth/session/check 一致）。"""
    user_repo = UserRepository(db)
    user_shadow = user_repo.get_by_id(user.user_id)

    if not user_shadow:
        raise ResourceNotFoundError(resource_type="user", resource_id=user.user_id)

    from core.auth.user_profile import profile_fields
    from core.db.models import LocalUser

    local = db.query(LocalUser).filter(LocalUser.user_id == user.user_id).first()
    meta = dict(user_shadow.extra_data or {})

    from core.auth.local_user_policy import ce_onboarding_required, signs_in_with_own_password

    data = {
        "user_id": user_shadow.user_id,
        "user_center_id": user_shadow.user_center_id,
        "username": user_shadow.username,
        "email": user_shadow.email,
        "avatar": user_shadow.avatar_url,
        "avatar_url": user_shadow.avatar_url,
        **profile_fields(user_shadow, local),
        "department": meta.get("department"),
        "auth_source": "local" if local else "external",
        "can_change_password": bool(local) and signs_in_with_own_password(meta),
        "must_change_password": bool(meta.get("must_change_password")),
        "onboarding_required": ce_onboarding_required(meta),
        "created_at": user_shadow.created_at.isoformat(),
    }

    from core.auth.edition import extend_current_account

    data = extend_current_account(db, str(user.user_id), data)

    from core.auth.capabilities import account_capability_payload

    # Effective permissions (same fields as /v1/auth/session/check), so API-key
    # callers without a session cookie can read them too.
    data.update(account_capability_payload(db, str(user.user_id)))

    return success_response(data=data, message="User information retrieved successfully")


class UpdateMyProfileRequest(BaseModel):
    """Profile fields the current user can self-update (all optional, updated only when provided)."""

    nickname: Optional[str] = Field(None, description="用户名（昵称），1-32 位")
    real_name: Optional[str] = Field(None, description="真实姓名")
    phone: Optional[str] = Field(None, description="联系电话")


class ChangeMyPasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


@router.patch("/me", summary="更新当前用户资料（本地账号可改 nickname / real_name / phone）")
def update_current_user_info(
    payload: UpdateMyProfileRequest,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """更新当前用户资料（nickname / real_name / phone，仅传的字段才更新）。仅本地账号可改，外部 SSO 用户需到身份源修改。"""
    from core.db.models import LocalUser
    from core.infra.exceptions import ValidationError
    from core.auth.local_users import LocalUserService

    local = db.query(LocalUser).filter(LocalUser.user_id == user.user_id).first()
    if not local:
        raise AccessDeniedError(
            message="仅本地账号可在此修改资料",
            reason="external SSO users must update profile in their identity provider",
        )

    service = LocalUserService(db)
    result = service.update_profile(
        user_id=user.user_id,
        nickname=payload.nickname,
        real_name=payload.real_name,
        phone=payload.phone,
    )
    if not result.ok:
        raise ValidationError(
            errors=[{"message": result.message or "更新失败"}], message=result.message or "更新失败"
        )

    return success_response(data=result.user_info, message=result.message)


@router.put("/me/password", summary="修改当前本地账号密码")
def change_my_password(
    payload: ChangeMyPasswordRequest,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Verify the current password, save the replacement, and clear the first-login flag."""
    from core.auth.local_users import LocalUserService

    result = LocalUserService(db).change_password(
        user_id=user.user_id,
        old_password=payload.old_password,
        new_password=payload.new_password,
    )
    if not result.ok:
        raise ValidationError(
            errors=[{"field": "password", "message": result.message}],
            message=result.message,
        )
    return success_response(
        data={"user_id": user.user_id, "must_change_password": False},
        message=result.message,
    )


@router.post("/me/onboarding/complete", summary="完成 CE 首次初始化")
def complete_my_onboarding(
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Complete the CE bootstrap-owner setup after a usable main model exists.

    Language, service endpoints, and memory preferences are saved by
    their existing APIs as each wizard step advances. This endpoint is the
    final, idempotent checkpoint that unlocks the normal application shell.
    """
    from core.db.models import ModelProvider, ModelRoleAssignment
    from core.auth.constants import CE_ONBOARDING_VERSION

    if settings.edition.edition != "ce":
        raise AccessDeniedError(
            message="首次初始化仅适用于社区版",
            reason="onboarding is a CE bootstrap flow",
        )

    user_repo = UserRepository(db)
    shadow = user_repo.get_by_id(user.user_id)
    if shadow is None:
        raise ResourceNotFoundError(resource_type="user", resource_id=user.user_id)

    meta = dict(shadow.extra_data or {})
    if not meta.get("ce_default_admin"):
        raise AccessDeniedError(
            message="当前账号不是社区版实例管理员",
            reason="only the CE bootstrap owner can complete instance onboarding",
        )
    if meta.get("must_change_password"):
        raise ValidationError(
            errors=[{"field": "password", "message": "请先修改默认密码"}],
            message="请先修改默认密码",
        )

    main_model = (
        db.query(ModelRoleAssignment)
        .join(ModelProvider, ModelProvider.provider_id == ModelRoleAssignment.provider_id)
        .filter(
            ModelRoleAssignment.role_key == "main_agent",
            ModelProvider.provider_type == "chat",
            ModelProvider.is_active.is_(True),
        )
        .first()
    )
    if main_model is None:
        raise ValidationError(
            errors=[{"field": "model", "message": "请先配置并启用主对话模型"}],
            message="请先配置并启用主对话模型",
        )

    meta["onboarding_completed_version"] = CE_ONBOARDING_VERSION
    meta.pop("onboarding_required", None)
    user_repo.update(user.user_id, {"extra_data": meta})
    return success_response(
        data={
            "user_id": user.user_id,
            "onboarding_required": False,
            "onboarding_completed_version": CE_ONBOARDING_VERSION,
        },
        message="首次初始化已完成",
    )


# ── Avatar management ────────────────────────────────────────────────────────
# Three write operations + one read:
#   POST   /v1/me/avatar           upload an image, store it to storage
#   PUT    /v1/me/avatar           set to a known URL (default avatar)
#   DELETE /v1/me/avatar           clear the custom avatar, back to default
#   GET    /v1/users/{uid}/avatar/raw  read the uploaded avatar byte stream


class SetAvatarUrlRequest(BaseModel):
    """Set the avatar via URL (used for choosing a built-in default avatar)."""

    avatar_url: Optional[str] = Field(None, description="头像 URL；传 null 等价于 DELETE")


def _persist_avatar_url(
    db: Session,
    user_repo: UserRepository,
    user_shadow,
    new_avatar_url: Optional[str],
    new_storage_key: Optional[str],
) -> dict:
    """Uniformly update avatar_url + extra_data['avatar_storage_key'] + clean up the old file."""
    meta = dict(user_shadow.extra_data or {})
    _delete_old_avatar_storage(meta)
    if new_storage_key:
        meta["avatar_storage_key"] = new_storage_key
    else:
        meta.pop("avatar_storage_key", None)
    user_repo.update(
        user_shadow.user_id,
        {
            "avatar_url": new_avatar_url,
            "extra_data": meta,
        },
    )
    return {
        "user_id": user_shadow.user_id,
        "avatar_url": new_avatar_url,
    }


@router.post("/me/avatar", summary="上传自定义头像（multipart）")
def upload_my_avatar(
    file: UploadFile = File(..., description="头像图片，≤2MB，支持 png/jpg/webp/gif"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """上传自定义头像图片（≤2MB，支持 png/jpg/webp/gif），写入存储并更新用户头像 URL，自动清理旧文件。"""
    content_type = (file.content_type or "").lower()
    ext = _AVATAR_MIME_TO_EXT.get(content_type)
    if not ext:
        raise ValidationError(
            errors=[{"field": "file", "message": f"不支持的图片类型：{content_type or '未知'}"}],
            message="头像仅支持 PNG / JPG / WEBP / GIF",
        )

    file_bytes = file.file.read()
    if not file_bytes:
        raise ValidationError(
            errors=[{"field": "file", "message": "文件内容为空"}],
            message="头像文件为空",
        )
    if len(file_bytes) > _AVATAR_MAX_BYTES:
        raise ValidationError(
            errors=[
                {"field": "file", "message": f"超过 {_AVATAR_MAX_BYTES // 1024 // 1024}MB 上限"}
            ],
            message="头像文件过大",
        )

    user_repo = UserRepository(db)
    user_shadow = user_repo.get_by_id(user.user_id)
    if not user_shadow:
        raise ResourceNotFoundError(resource_type="user", resource_id=user.user_id)

    env = deployment_environment()
    storage_key = f"{env}/avatars/{user.user_id}/{uuid.uuid4().hex}.{ext}"
    try:
        get_storage().upload_bytes(file_bytes, storage_key)
    except Exception as exc:  # noqa: BLE001
        logger.error("avatar_upload_failed", user_id=user.user_id, error=str(exc))
        raise HTTPException(status_code=500, detail=f"头像上传失败：{exc}")

    new_url = _build_avatar_raw_url(user.user_id)
    data = _persist_avatar_url(db, user_repo, user_shadow, new_url, storage_key)
    return success_response(data=data, message="头像已更新")


@router.put("/me/avatar", summary="将头像设置成已知 URL（如内置默认头像）")
def set_my_avatar_url(
    payload: SetAvatarUrlRequest,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """将头像设置为已知 URL（仅允许内置默认头像白名单），传 null 等价于清除头像。"""
    new_url = (payload.avatar_url or "").strip() or None
    if new_url is not None:
        if len(new_url) > 1024:
            raise ValidationError(
                errors=[{"field": "avatar_url", "message": "URL 过长"}],
                message="头像 URL 过长",
            )
        if not any(p.match(new_url) for p in _AVATAR_URL_DEFAULT_PATTERNS):
            raise ValidationError(
                errors=[{"field": "avatar_url", "message": "仅允许设置成内置默认头像"}],
                message="不支持的头像 URL；如需自定义头像请使用上传接口",
            )

    user_repo = UserRepository(db)
    user_shadow = user_repo.get_by_id(user.user_id)
    if not user_shadow:
        raise ResourceNotFoundError(resource_type="user", resource_id=user.user_id)

    data = _persist_avatar_url(db, user_repo, user_shadow, new_url, None)
    return success_response(data=data, message="头像已更新")


@router.delete("/me/avatar", summary="清除头像，回到默认")
def clear_my_avatar(
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """清除当前用户的自定义头像，回到默认头像，并删除旧的头像存储文件。"""
    user_repo = UserRepository(db)
    user_shadow = user_repo.get_by_id(user.user_id)
    if not user_shadow:
        raise ResourceNotFoundError(resource_type="user", resource_id=user.user_id)
    data = _persist_avatar_url(db, user_repo, user_shadow, None, None)
    return success_response(data=data, message="头像已清除")


@router.get(
    "/users/{user_id}/avatar/raw",
    summary="读取用户上传头像的原始字节",
    response_class=Response,
)
def get_user_avatar_raw(
    user_id: str = Path(..., description="目标用户 ID"),
    _user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """同源 cookie 鉴权后，已登录用户可读取其他用户的头像。"""
    user_repo = UserRepository(db)
    target = user_repo.get_by_id(user_id)
    if not target:
        raise ResourceNotFoundError(resource_type="user", resource_id=user_id)

    storage_key = (target.extra_data or {}).get("avatar_storage_key")
    if not storage_key:
        raise HTTPException(status_code=404, detail="该用户未上传自定义头像")

    try:
        data = get_storage().download_bytes(storage_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("avatar_read_failed", user_id=user_id, error=str(exc))
        raise HTTPException(status_code=404, detail="头像文件不存在")

    ext = storage_key.rsplit(".", 1)[-1].lower()
    mime = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "webp": "image/webp",
        "gif": "image/gif",
    }.get(ext, "application/octet-stream")
    return Response(
        content=data,
        media_type=mime,
        headers={"Cache-Control": "private, max-age=86400"},
    )

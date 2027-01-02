"""User management API routes (v1)."""

import re
import time
import uuid
from typing import Optional

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.config.environment import deployment_environment
from core.foundation.config.settings import settings
from core.foundation.db.engine import get_db
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import UserShadow
from core.foundation.db.repository import UserRepository
from core.foundation.infra.exceptions import (
    AccessDeniedError,
    ResourceNotFoundError,
    ValidationError,
)
from core.foundation.infra.logging import get_logger
from core.foundation.infra.responses import success_response
from core.foundation.infra.time import utc_now
from core.workspace.files.storage import get_storage
from fastapi import APIRouter, Depends, File, HTTPException, Path, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

logger = get_logger(__name__)
router = APIRouter(prefix="/v1", tags=["Users"])

_AVATAR_MAX_BYTES = 2 * 1024 * 1024  # 2 MB
_AVATAR_MIME_TO_EXT = {
    "image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg", "image/webp": "webp", "image/gif": "gif",
}
_AVATAR_EXT_TO_MIME = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif",
}
_AVATAR_URL_DEFAULT_PATTERNS = (
    re.compile(r"^/icons/avatar/avatar-[1-8]\.png$"),
    re.compile(r"^/home/default-avatar\.svg$"),
)


def _build_avatar_raw_url(user_id: str) -> str:
    return f"/v1/users/{user_id}/avatar/raw?v={int(time.time())}"


def _delete_old_avatar_storage(old_key: str) -> None:
    try:
        get_storage().delete(old_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("avatar_old_delete_failed", storage_key=old_key, error=str(exc))


def _require_user_shadow(db: Session, user_id: str):
    repo = UserRepository(db)
    shadow = repo.get_by_id(user_id)
    if not shadow:
        raise ResourceNotFoundError(resource_type="user", resource_id=user_id)
    return repo, shadow


@router.get("/me", summary="获取当前用户资料")
def get_current_user_info(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    """获取当前登录用户的账号、个人资料与生效权限。"""
    _, user_shadow = _require_user_shadow(db, user.user_id)
    from core.foundation.auth.accounts.local_user_policy import (
        ce_onboarding_required,
        signs_in_with_own_password,
    )
    from core.foundation.auth.accounts.user_profile import profile_fields
    from core.foundation.auth.capabilities import account_capability_payload
    from core.foundation.auth.edition import extend_current_account
    from core.foundation.db.models import LocalUser

    local = db.query(LocalUser).filter(LocalUser.user_id == user.user_id).first()
    meta = dict(user_shadow.extra_data or {})
    data = {
        "user_id": user_shadow.user_id, "user_center_id": user_shadow.user_center_id,
        "username": user_shadow.username, "email": user_shadow.email,
        "avatar": user_shadow.avatar_url, "avatar_url": user_shadow.avatar_url,
        **profile_fields(user_shadow, local),
        "department": meta.get("department"),
        "auth_source": "local" if local else "external",
        "can_change_password": bool(local) and signs_in_with_own_password(meta),
        "must_change_password": bool(meta.get("must_change_password")),
        "onboarding_required": ce_onboarding_required(meta),
        "created_at": user_shadow.created_at.isoformat(),
    }
    data = extend_current_account(db, str(user.user_id), data)
    data.update(account_capability_payload(db, str(user.user_id)))
    return success_response(data=data, message="User information retrieved successfully")


class UpdateMyProfileRequest(BaseModel):
    nickname: Optional[str] = Field(None, description="用户名（昵称），1-32 位")
    real_name: Optional[str] = Field(None, description="真实姓名")
    phone: Optional[str] = Field(None, description="联系电话")


class ChangeMyPasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


class SetAvatarUrlRequest(BaseModel):
    avatar_url: Optional[str] = Field(None, description="头像 URL；传 null 等价于 DELETE")


@router.patch("/me", summary="更新当前用户资料（本地账号可改 nickname / real_name / phone）")
def update_current_user_info(
    payload: UpdateMyProfileRequest, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    """更新当前用户资料（仅本地账号可改）。"""
    from core.foundation.auth.accounts.local_users import LocalUserService
    from core.foundation.db.models import LocalUser

    if not db.query(LocalUser).filter(LocalUser.user_id == user.user_id).first():
        raise AccessDeniedError(
            message="仅本地账号可在此修改资料",
            reason="external SSO users must update profile in their identity provider",
        )
    result = LocalUserService(db).update_profile(
        user_id=user.user_id, nickname=payload.nickname, real_name=payload.real_name, phone=payload.phone,
    )
    if not result.ok:
        msg = result.message or "更新失败"
        raise ValidationError(errors=[{"message": msg}], message=msg)
    return success_response(data=result.user_info, message=result.message)


@router.put("/me/password", summary="修改当前本地账号密码")
def change_my_password(
    payload: ChangeMyPasswordRequest, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Verify the current password, save the replacement, and clear the first-login flag."""
    from core.foundation.auth.accounts.local_users import LocalUserService

    result = LocalUserService(db).change_password(
        user_id=user.user_id, old_password=payload.old_password, new_password=payload.new_password,
    )
    if not result.ok:
        raise ValidationError(errors=[{"field": "password", "message": result.message}], message=result.message)
    return success_response(data={"user_id": user.user_id, "must_change_password": False}, message=result.message)


@router.post("/me/onboarding/complete", summary="完成 CE 首次初始化")
def complete_my_onboarding(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    """Complete the CE bootstrap-owner setup after a usable main model exists.

    Language, service endpoints, and memory preferences are saved by
    their existing APIs as each wizard step advances. This endpoint is the
    final, idempotent checkpoint that unlocks the normal application shell.
    """
    from core.foundation.auth.constants import CE_ONBOARDING_VERSION
    from core.foundation.db.models import ModelProvider, ModelRoleAssignment

    if settings.edition.edition != "ce":
        raise AccessDeniedError(message="首次初始化仅适用于社区版", reason="onboarding is a CE bootstrap flow")
    _, shadow = _require_user_shadow(db, user.user_id)
    meta = dict(shadow.extra_data or {})
    if not meta.get("ce_default_admin"):
        raise AccessDeniedError(message="当前账号不是社区版实例管理员", reason="only the CE bootstrap owner can complete instance onboarding")
    if meta.get("must_change_password"):
        raise ValidationError(errors=[{"field": "password", "message": "请先修改默认密码"}], message="请先修改默认密码")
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
        raise ValidationError(errors=[{"field": "model", "message": "请先配置并启用主对话模型"}], message="请先配置并启用主对话模型")
    shadow.updated_at = utc_now()
    merge_json(
        db, UserShadow.extra_data, UserShadow.user_id == user.user_id,
        {"onboarding_completed_version": CE_ONBOARDING_VERSION}, remove=("onboarding_required",),
    )
    db.commit()
    return success_response(
        data={"user_id": user.user_id, "onboarding_required": False, "onboarding_completed_version": CE_ONBOARDING_VERSION},
        message="首次初始化已完成",
    )


def _persist_avatar_url(
    db: Session, user_id: str, new_avatar_url: Optional[str], new_storage_key: Optional[str],
) -> dict:
    # Two uploads at once each delete the file the other replaced, not the same one twice.
    shadow = db.query(UserShadow).filter(UserShadow.user_id == user_id).populate_existing().with_for_update().one()
    old_key = (shadow.extra_data or {}).get("avatar_storage_key")
    shadow.avatar_url, shadow.updated_at = new_avatar_url, utc_now()
    merge_json(
        db, UserShadow.extra_data, UserShadow.user_id == user_id,
        {"avatar_storage_key": new_storage_key} if new_storage_key else {},
        remove=() if new_storage_key else ("avatar_storage_key",),
    )
    db.commit()
    if old_key:
        _delete_old_avatar_storage(old_key)
    return {"user_id": user_id, "avatar_url": new_avatar_url}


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
        raise ValidationError(errors=[{"field": "file", "message": f"不支持的图片类型：{content_type or '未知'}"}], message="头像仅支持 PNG / JPG / WEBP / GIF")
    file_bytes = file.file.read()
    if not file_bytes:
        raise ValidationError(errors=[{"field": "file", "message": "文件内容为空"}], message="头像文件为空")
    if len(file_bytes) > _AVATAR_MAX_BYTES:
        raise ValidationError(errors=[{"field": "file", "message": f"超过 {_AVATAR_MAX_BYTES // 1024 // 1024}MB 上限"}], message="头像文件过大")

    _require_user_shadow(db, user.user_id)
    storage_key = f"{deployment_environment()}/avatars/{user.user_id}/{uuid.uuid4().hex}.{ext}"
    try:
        get_storage().upload_bytes(file_bytes, storage_key)
    except Exception as exc:  # noqa: BLE001
        logger.error("avatar_upload_failed", user_id=user.user_id, error=str(exc))
        raise HTTPException(status_code=500, detail=f"头像上传失败：{exc}")
    data = _persist_avatar_url(db, user.user_id, _build_avatar_raw_url(user.user_id), storage_key)
    return success_response(data=data, message="头像已更新")


@router.put("/me/avatar", summary="将头像设置成已知 URL（如内置默认头像）")
def set_my_avatar_url(
    payload: SetAvatarUrlRequest, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    """将头像设置为已知 URL（仅允许内置默认头像白名单），传 null 等价于清除头像。"""
    new_url = (payload.avatar_url or "").strip() or None
    if new_url is not None:
        if len(new_url) > 1024:
            raise ValidationError(errors=[{"field": "avatar_url", "message": "URL 过长"}], message="头像 URL 过长")
        if not any(p.match(new_url) for p in _AVATAR_URL_DEFAULT_PATTERNS):
            raise ValidationError(errors=[{"field": "avatar_url", "message": "仅允许设置成内置默认头像"}], message="不支持的头像 URL；如需自定义头像请使用上传接口")
    _require_user_shadow(db, user.user_id)
    return success_response(data=_persist_avatar_url(db, user.user_id, new_url, None), message="头像已更新")


@router.delete("/me/avatar", summary="清除头像，回到默认")
def clear_my_avatar(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    """清除当前用户的自定义头像，回到默认头像，并删除旧的头像存储文件。"""
    _require_user_shadow(db, user.user_id)
    return success_response(data=_persist_avatar_url(db, user.user_id, None, None), message="头像已清除")


@router.get("/users/{user_id}/avatar/raw", summary="读取用户上传头像的原始字节", response_class=Response)
def get_user_avatar_raw(
    user_id: str = Path(..., description="目标用户 ID"),
    _user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """同源 cookie 鉴权后，已登录用户可读取其他用户的头像。"""
    _, target = _require_user_shadow(db, user_id)
    storage_key = (target.extra_data or {}).get("avatar_storage_key")
    if not storage_key:
        raise HTTPException(status_code=404, detail="该用户未上传自定义头像")
    try:
        data = get_storage().download_bytes(storage_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("avatar_read_failed", user_id=user_id, error=str(exc))
        raise HTTPException(status_code=404, detail="头像文件不存在")
    mime = _AVATAR_EXT_TO_MIME.get(storage_key.rsplit(".", 1)[-1].lower(), "application/octet-stream")
    return Response(content=data, media_type=mime, headers={"Cache-Control": "private, max-age=86400"})

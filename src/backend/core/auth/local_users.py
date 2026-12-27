"""Local account registration, login, password changes and profile edits."""
from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional

from core.auth import local_user_policy
from core.auth.constants import ADMIN_PROFILE_KEY, EMAIL_PATTERN, USERNAME_PATTERN
from core.auth.edition import (
    add_account_to_scope,
    add_invited_account_to_scope,
    claim_registration_credential,
    list_account_scopes,
    registration_credential_id,
    validate_account_scope,
    validate_registration_credential,
)
from core.auth.password import hash_password, verify_password
from core.config.settings import settings
from core.db.json_merge import merge_json
from core.db.models import LocalUser, UserShadow
from core.db.repository import AuditLogRepository, LocalUserRepository, UserRepository
from core.infra.logging import get_logger
from core.infra.time import utc_now
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

logger = get_logger(__name__)

# Longest value the local_users columns hold, with the name shown to people.
_REAL_NAME_MAX = (64, "真实姓名")
_PHONE_MAX = (32, "联系方式")
_SIGN_IN_REFUSALS = {"disabled": "账号已被禁用", "pending": "账号待审核"}


def _too_long(value: Optional[str], limit: tuple[int, str]) -> Optional[str]:
    size, label = limit
    return f"{label}长度不能超过 {size} 位" if len((value or "").strip()) > size else None


def sign_in_refusal(db: Session, user_id: str) -> Optional[str]:
    """Why this account may not sign in, whichever way it proved who it is; None when it may.

    An external SSO user without a local account has no status here."""
    status = db.query(LocalUser.status).filter(LocalUser.user_id == user_id).scalar()
    return _SIGN_IN_REFUSALS.get(status)


@dataclass
class RegisterResult:
    ok: bool
    message: str
    user_id: Optional[str] = None
    user_info: Optional[Dict[str, Any]] = None


@dataclass
class LoginResult:
    ok: bool
    message: str
    user_id: Optional[str] = None
    user_info: Optional[Dict[str, Any]] = None


class LocalUserService:
    """Encapsulates local account registration, login, and profile operations."""

    def __init__(self, db: Session):
        self.db = db
        self.user_repo = UserRepository(db)
        self.local_repo = LocalUserRepository(db)
        self.audit_repo = AuditLogRepository(db)

    def _validate_account_fields(
        self, *, username: str, nickname: str, email: Optional[str], password: str,
        require_nickname: bool, require_email: bool, status: Optional[str] = None,
        real_name: Optional[str] = None, phone: Optional[str] = None,
    ) -> Optional[str]:
        if not username:
            return "账号不能为空"
        if not USERNAME_PATTERN.match(username):
            return "账号只能包含英文、数字、下划线，长度 2-32 位"
        if require_nickname and not nickname:
            return "用户名不能为空"
        if len(nickname) > 32:
            return "用户名长度不能超过 32 位"
        if require_email and not email:
            return "邮箱不能为空"
        if email and not EMAIL_PATTERN.match(email):
            return "邮箱格式不正确"
        if err := _too_long(real_name, _REAL_NAME_MAX) or _too_long(phone, _PHONE_MAX):
            return err
        if len(password) < settings.auth.password_min_length:
            return f"密码长度至少 {settings.auth.password_min_length} 位"
        if status is not None and status not in ("active", "disabled", "pending"):
            return "状态不合法"
        return self._taken(username, email)

    def _taken(self, username: str, email: Optional[str]) -> Optional[str]:
        if self.db.query(UserShadow).filter(UserShadow.username == username).first() is not None:
            return "账号已被占用"
        if email and self.db.query(UserShadow).filter(UserShadow.email == email).first() is not None:
            return "邮箱已被使用"
        return None

    def _creation_failed(self, verb: str, username: str, email: Optional[str], error: Exception) -> RegisterResult:
        """Roll back and say why without the database's own words: they hold the SQL and its
        parameters, the password hash among them."""
        self.db.rollback()
        if isinstance(error, IntegrityError) and (taken := self._taken(username, email)):
            return RegisterResult(False, taken)  # another request took it after our check
        logger.error("local_account_create_failed", username=username, error_type=type(error).__name__)
        return RegisterResult(False, f"{verb}失败，请稍后重试")

    def _insert_local_shadow(self, user_id: str, username: str, email: Optional[str]) -> None:
        self.db.add(UserShadow(
            user_id=user_id, user_center_id=user_id, username=username, email=email,
            avatar_url=None, extra_data={"auth_source": "local"}, last_sync_at=utc_now(),
        ))
        self.db.flush()

    def _insert_local_user(
        self, *, user_id: str, password: str, nickname: str,
        real_name: Optional[str], phone: Optional[str], status: str, invited_by_code: Optional[str],
    ) -> None:
        self.local_repo.create({
            "user_id": user_id,
            "password_hash": hash_password(password),
            "nickname": nickname,
            "real_name": (real_name or "").strip() or None,
            "phone": (phone or "").strip() or None,
            "status": status,
            "invited_by_code": invited_by_code,
            "password_updated_at": utc_now(),
        })

    def _audit_user(self, user_id: str, action: str, details: Dict[str, Any]) -> None:
        self.audit_repo.create({
            "user_id": user_id, "action": action, "resource_type": "user",
            "resource_id": user_id, "details": details, "status": "success",
        })

    def register(
        self, code: str, username: str, password: str, nickname: Optional[str] = None,
        email: Optional[str] = None, real_name: Optional[str] = None, phone: Optional[str] = None,
    ) -> RegisterResult:
        username = (username or "").strip()
        nickname = (nickname or "").strip()
        email = (email or "").strip().lower() or None
        password, code = password or "", (code or "").strip()

        if err := self._validate_account_fields(
            username=username, nickname=nickname, email=email, password=password,
            require_nickname=True, require_email=True, real_name=real_name, phone=phone,
        ):
            return RegisterResult(False, err)

        from core.auth.edition import account_capacity_block_reason

        if seat_block := account_capacity_block_reason(self.db):
            return RegisterResult(False, seat_block)
        ok, reason, invite = validate_registration_credential(self.db, code)
        if not ok:
            return RegisterResult(False, reason or "注册码无效")

        user_id = f"user_{uuid.uuid4().hex[:16]}"
        try:
            self._insert_local_shadow(user_id, username, email)
            cred_id = registration_credential_id(invite)
            self._insert_local_user(
                user_id=user_id, password=password, nickname=nickname,
                real_name=real_name, phone=phone, status="active", invited_by_code=cred_id,
            )
            add_invited_account_to_scope(self.db, invite, user_id)
            claimed_ok, claim_reason = claim_registration_credential(self.db, code, user_id)
            if not claimed_ok:
                self.db.rollback()
                return RegisterResult(False, claim_reason or "注册码已被使用")
            self._audit_user(user_id, "user.register_local", {"invite_code": cred_id})
            self.db.commit()
        except Exception as exc:  # noqa: BLE001
            return self._creation_failed("注册", username, email, exc)
        return RegisterResult(True, "注册成功", user_id=user_id, user_info=self._build_user_info(user_id, username))

    def create_by_admin(
        self, username: str, password: str, *, nickname: Optional[str] = None,
        email: Optional[str] = None, real_name: Optional[str] = None, phone: Optional[str] = None,
        status: str = "active", scope_id: Optional[str] = None, scope_role: str = "member",
        actor: Optional[str] = None,
    ) -> RegisterResult:
        """Create a local account directly from the Config console."""
        username = (username or "").strip()
        nickname = (nickname or "").strip() or username
        email = (email or "").strip().lower() or None
        password = password or ""
        status = (status or "active").strip()
        scope_role = (scope_role or "member").strip() or "member"

        if err := self._validate_account_fields(
            username=username, nickname=nickname, email=email, password=password,
            require_nickname=False, require_email=False, status=status, real_name=real_name, phone=phone,
        ):
            return RegisterResult(False, err)
        if not validate_account_scope(self.db, scope_id):
            return RegisterResult(False, "目标范围不存在")

        from core.auth.edition import account_capacity_block_reason

        if seat_block := account_capacity_block_reason(self.db):
            return RegisterResult(False, seat_block)

        user_id = f"user_{uuid.uuid4().hex[:16]}"
        try:
            self._insert_local_shadow(user_id, username, email)
            self._insert_local_user(
                user_id=user_id, password=password, nickname=nickname,
                real_name=real_name, phone=phone, status=status, invited_by_code=None,
            )
            add_account_to_scope(self.db, scope_id, user_id, scope_role)
            self._audit_user(user_id, "user.create_admin", {
                "created_by": actor or "config_admin",
                "scope_id": scope_id, "scope_role": scope_role if scope_id else None,
            })
            self.db.commit()
        except Exception as exc:  # noqa: BLE001
            return self._creation_failed("创建", username, email, exc)
        return RegisterResult(True, "创建成功", user_id=user_id, user_info=self._build_user_info(user_id, username))

    def _unique_username(self, base: str) -> str:
        base = (base or "").strip() or "oa_user"
        candidate, suffix = base, 0
        while self.db.query(UserShadow).filter(UserShadow.username == candidate).first() is not None:
            suffix += 1
            candidate = f"{base}_{suffix}"
        return candidate

    def get_or_create_external_account(
        self, *, external_id: str, username: Optional[str] = None,
        real_name: Optional[str] = None, source: str = "oa_sso",
    ) -> tuple[UserShadow, bool]:
        """Idempotently create a local account keyed by ``users_shadow.user_center_id`` (caller commits)."""
        external_id = (external_id or "").strip()
        if not external_id:
            raise ValueError("external_id is required")
        if (existing := self.user_repo.get_by_user_center_id(external_id)) is not None:
            return existing, False

        from core.auth.edition import AccountCapacityExceeded, account_capacity_block_reason

        if block := account_capacity_block_reason(self.db):
            raise AccountCapacityExceeded(block)

        final_username = self._unique_username((username or external_id).strip() or external_id)
        user_id = f"user_{uuid.uuid4().hex[:16]}"
        shadow = UserShadow(
            user_id=user_id, user_center_id=external_id, username=final_username,
            email=None, avatar_url=None, extra_data={"auth_source": source, "external_id": external_id},
            last_sync_at=utc_now(),
        )
        try:
            with self.db.begin_nested():
                self.db.add(shadow)
                self.db.flush()
        except IntegrityError:
            existing = self.user_repo.get_by_user_center_id(external_id)
            if existing is None:
                raise
            return existing, False

        self._insert_local_user(
            user_id=user_id, password=secrets.token_urlsafe(24),
            nickname=(real_name or "").strip() or final_username,
            real_name=real_name, phone=None, status="active", invited_by_code=None,
        )
        return shadow, True

    def authenticate(self, identifier: str, password: str) -> LoginResult:
        """Log in by username or email."""
        identifier = (identifier or "").strip()
        if not identifier or not password:
            return LoginResult(False, "账号或密码为空")
        if "@" in identifier:
            row = self.local_repo.get_by_email(identifier.lower())
        else:
            row = self.local_repo.get_by_username(identifier) or self.local_repo.get_by_email(identifier.lower())
        if not row:
            return LoginResult(False, "账号或密码错误")
        local, shadow = row
        if refusal := _SIGN_IN_REFUSALS.get(local.status):
            return LoginResult(False, refusal)
        if not verify_password(password, local.password_hash):
            return LoginResult(False, "账号或密码错误")
        return LoginResult(
            True, "登录成功", user_id=shadow.user_id,
            user_info=self._build_user_info(shadow.user_id, shadow.username, shadow=shadow, local=local),
        )

    def change_password(self, user_id: str, old_password: str, new_password: str) -> LoginResult:
        local = self.local_repo.get(user_id)
        if not local:
            return LoginResult(False, "账号不存在")
        shadow = self.user_repo.get_by_id(user_id)
        if not local_user_policy.signs_in_with_own_password(shadow.extra_data if shadow else None):
            return LoginResult(False, "该账号由单位统一登录，请到统一身份认证系统修改密码")
        if not verify_password(old_password, local.password_hash):
            return LoginResult(False, "原密码错误")
        if len(new_password or "") < settings.auth.password_min_length:
            return LoginResult(False, f"新密码长度至少 {settings.auth.password_min_length} 位")
        if verify_password(new_password, local.password_hash):
            return LoginResult(False, "新密码不能与原密码相同")
        now = utc_now()
        local.password_hash = hash_password(new_password)
        local.password_updated_at = local.updated_at = now
        if shadow is not None:
            shadow.updated_at = now
            merge_json(self.db, UserShadow.extra_data, UserShadow.user_id == user_id, {}, remove=("must_change_password",))
        self.db.commit()
        if shadow is not None:
            self.db.refresh(shadow)
        return LoginResult(True, "密码修改成功", user_id=user_id)

    def _build_user_info(
        self, user_id: str, username: str, shadow: Optional[UserShadow] = None, local: Optional[LocalUser] = None,
    ) -> Dict[str, Any]:
        shadow = shadow or self.user_repo.get_by_id(user_id)
        if local is None:
            local = self.local_repo.get(user_id)
        meta = dict(shadow.extra_data or {}) if shadow else {}
        return {
            "user_center_id": user_id, "username": username,
            "email": shadow.email if shadow else None, "avatar_url": shadow.avatar_url if shadow else None,
            "nickname": local.nickname if local else None, "real_name": local.real_name if local else None,
            "auth_source": "local",
            "must_change_password": bool(meta.get("must_change_password")),
            "onboarding_required": local_user_policy.ce_onboarding_required(meta),
            "teams": list_account_scopes(self.db, user_id),
        }

    def update_by_admin(
        self, user_id: str, *, nickname: Optional[str] = None, email: Optional[str] = None,
        real_name: Optional[str] = None, phone: Optional[str] = None, actor: Optional[str] = None,
    ) -> LoginResult:
        """Edit a user's basic info from the Config console (local and external SSO users)."""
        from core.auth import user_profile

        # The stored override is read, changed and written back: hold the row meanwhile.
        shadow = (self.db.query(UserShadow).filter(UserShadow.user_id == user_id)
                  .populate_existing().with_for_update().first())
        if not shadow:
            return LoginResult(False, "用户不存在")
        local = self.local_repo.get(user_id)
        current = user_profile.profile_fields(shadow, local)
        updates: Dict[str, Optional[str]] = {}
        for field_name, raw_val, max_len, label in (
            ("nickname", nickname, 32, "用户名"),
            ("real_name", real_name, *_REAL_NAME_MAX),
            ("phone", phone, *_PHONE_MAX),
        ):
            if raw_val is None:
                continue
            cleaned = raw_val.strip() or None
            if field_name == "nickname" and not cleaned and local is not None:
                return LoginResult(False, "用户名不能为空")
            if cleaned and len(cleaned) > max_len:
                return LoginResult(False, f"{label}长度不能超过 {max_len} 位")
            if cleaned != current[field_name]:
                updates[field_name] = cleaned

        new_email, email_changed = None, False
        if email is not None:
            new_email = email.strip().lower() or None
            if new_email and not EMAIL_PATTERN.match(new_email):
                return LoginResult(False, "邮箱格式不正确")
            if new_email != shadow.email:
                if new_email and self.db.query(UserShadow).filter(UserShadow.email == new_email, UserShadow.user_id != user_id).first() is not None:
                    return LoginResult(False, "邮箱已被使用")
                email_changed = True
        if not updates and not email_changed:
            return LoginResult(True, "未作修改", user_id=user_id)

        now = utc_now()
        if local is not None:
            for k, v in updates.items():
                setattr(local, k, v)
            local.updated_at = now
        else:
            override = user_profile.admin_profile(shadow.extra_data)
            override.update(updates)
            if email_changed:
                override["email"] = new_email
        if email_changed:
            shadow.email = new_email
        shadow.updated_at = now

        changed = list(updates) + (["email"] if email_changed else [])
        try:
            if local is None:
                merge_json(self.db, UserShadow.extra_data, UserShadow.user_id == user_id, {ADMIN_PROFILE_KEY: override})
            self._audit_user(user_id, "user.update_admin", {"updated_by": actor or "config_admin", "fields": changed})
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            return LoginResult(False, "邮箱已被使用")
        self.db.refresh(shadow)
        return LoginResult(True, "已更新", user_id=user_id)

    def update_profile(
        self, user_id: str, *, nickname: Optional[str] = None,
        real_name: Optional[str] = None, phone: Optional[str] = None,
    ) -> LoginResult:
        """Update editable profile fields of a local account."""
        local = self.local_repo.get(user_id)
        if not local:
            return LoginResult(False, "账号不存在")
        if nickname is not None:
            nickname = nickname.strip()
            if not nickname:
                return LoginResult(False, "用户名不能为空")
            if len(nickname) > 32:
                return LoginResult(False, "用户名长度不能超过 32 位")
        if err := _too_long(real_name, _REAL_NAME_MAX) or _too_long(phone, _PHONE_MAX):
            return LoginResult(False, err)
        if nickname is not None:
            local.nickname = nickname
        if real_name is not None:
            local.real_name = real_name.strip() or None
        if phone is not None:
            local.phone = phone.strip() or None
        local.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(local)
        shadow = self.user_repo.get_by_id(user_id)
        return LoginResult(
            True, "已更新", user_id=user_id,
            user_info=self._build_user_info(user_id, shadow.username if shadow else "", shadow=shadow, local=local),
        )

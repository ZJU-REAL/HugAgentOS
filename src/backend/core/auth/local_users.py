"""Local account registration, login, password changes and profile edits."""
from __future__ import annotations
from core.infra.time import utc_now
import secrets
import uuid
from typing import Any, Dict, Optional
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from core.auth.edition import add_account_to_scope, add_invited_account_to_scope, claim_registration_credential, list_account_scopes, registration_credential_id, validate_account_scope, validate_registration_credential
from core.auth.password import hash_password, verify_password
from core.config.settings import settings
from core.db.models import LocalUser, UserShadow
from core.db.repository import AuditLogRepository, LocalUserRepository, UserRepository
from core.auth import local_user_policy
from core.auth import local_users_constants
from dataclasses import dataclass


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
    """Encapsulates local account registration, login, and disabling logic. Transactions are completed within this service."""

    def __init__(self, db: Session):
        self.db = db
        self.user_repo = UserRepository(db)
        self.local_repo = LocalUserRepository(db)
        self.audit_repo = AuditLogRepository(db)

    # ── Registration ───────────────────────────────────────────
    def register(
        self,
        code: str,
        username: str,
        password: str,
        nickname: Optional[str] = None,
        email: Optional[str] = None,
        real_name: Optional[str] = None,
        phone: Optional[str] = None,
    ) -> RegisterResult:
        username = (username or "").strip()
        nickname = (nickname or "").strip()
        email = (email or "").strip().lower() or None
        password = password or ""
        code = (code or "").strip()

        if not username:
            return RegisterResult(False, "账号不能为空")
        if not local_users_constants.USERNAME_PATTERN.match(username):
            return RegisterResult(False, "账号只能包含英文、数字、下划线，长度 2-32 位")
        if not nickname:
            return RegisterResult(False, "用户名不能为空")
        if len(nickname) > 32:
            return RegisterResult(False, "用户名长度不能超过 32 位")
        if not email:
            return RegisterResult(False, "邮箱不能为空")
        if not local_users_constants.EMAIL_PATTERN.match(email):
            return RegisterResult(False, "邮箱格式不正确")
        if len(password) < settings.auth.password_min_length:
            return RegisterResult(False, f"密码长度至少 {settings.auth.password_min_length} 位")

        # Account uniqueness
        if self.db.query(UserShadow).filter(UserShadow.username == username).first() is not None:
            return RegisterResult(False, "账号已被占用")
        # Email uniqueness
        if self.db.query(UserShadow).filter(UserShadow.email == email).first() is not None:
            return RegisterResult(False, "邮箱已被使用")

        from core.auth.edition import account_capacity_block_reason

        seat_block = account_capacity_block_reason(self.db)
        if seat_block:
            return RegisterResult(False, seat_block)

        # First only validate the registration code (no state change); consume it after the user is successfully created
        ok, reason, invite = validate_registration_credential(self.db, code)
        if not ok:
            return RegisterResult(False, reason or "注册码无效")

        user_id = f"user_{uuid.uuid4().hex[:16]}"
        try:
            # Create users_shadow
            shadow = UserShadow(
                user_id=user_id,
                user_center_id=user_id,  # local accounts use user_id as center_id
                username=username,
                email=email,
                avatar_url=None,
                extra_data={"auth_source": "local"},
                last_sync_at=utc_now(),
            )
            self.db.add(shadow)
            self.db.flush()

            # Create local_users
            self.local_repo.create(
                {
                    "user_id": user_id,
                    "password_hash": hash_password(password),
                    "nickname": nickname,
                    "real_name": (real_name or "").strip() or None,
                    "phone": (phone or "").strip() or None,
                    "status": "active",
                    "invited_by_code": registration_credential_id(invite),
                    "password_updated_at": utc_now(),
                }
            )

            add_invited_account_to_scope(self.db, invite, user_id)

            # The shadow is now persisted; atomically consume the registration code (conditional UPDATE ensures concurrency safety)
            claimed_ok, claim_reason = claim_registration_credential(self.db, code, user_id)
            if not claimed_ok:
                self.db.rollback()
                return RegisterResult(False, claim_reason or "注册码已被使用")

            # Audit
            self.audit_repo.create(
                {
                    "user_id": user_id,
                    "action": "user.register_local",
                    "resource_type": "user",
                    "resource_id": user_id,
                    "details": {"invite_code": registration_credential_id(invite)},
                    "status": "success",
                }
            )

            self.db.commit()
        except Exception as exc:  # noqa: BLE001
            self.db.rollback()
            return RegisterResult(False, f"注册失败：{exc}")

        return RegisterResult(
            ok=True,
            message="注册成功",
            user_id=user_id,
            user_info=self._build_user_info(user_id, username),
        )

    # ── Direct account creation by admin ───────────────────────
    def create_by_admin(
        self,
        username: str,
        password: str,
        *,
        nickname: Optional[str] = None,
        email: Optional[str] = None,
        real_name: Optional[str] = None,
        phone: Optional[str] = None,
        status: str = "active",
        scope_id: Optional[str] = None,
        scope_role: str = "member",
        actor: Optional[str] = None,
    ) -> RegisterResult:
        """Create a local account directly from the Config console.

        Differences from :meth:`register`: no registration code required, email optional,
        initial status can be specified, and edition-specific scope binding is optional.
        """
        username = (username or "").strip()
        nickname = (nickname or "").strip() or username
        email = (email or "").strip().lower() or None
        password = password or ""
        status = (status or "active").strip()
        scope_role = (scope_role or "member").strip() or "member"

        if not username:
            return RegisterResult(False, "账号不能为空")
        if not local_users_constants.USERNAME_PATTERN.match(username):
            return RegisterResult(False, "账号只能包含英文、数字、下划线，长度 2-32 位")
        if len(nickname) > 32:
            return RegisterResult(False, "用户名长度不能超过 32 位")
        if email and not local_users_constants.EMAIL_PATTERN.match(email):
            return RegisterResult(False, "邮箱格式不正确")
        if len(password) < settings.auth.password_min_length:
            return RegisterResult(False, f"密码长度至少 {settings.auth.password_min_length} 位")
        if status not in ("active", "disabled", "pending"):
            return RegisterResult(False, "状态不合法")

        # Account uniqueness
        if self.db.query(UserShadow).filter(UserShadow.username == username).first() is not None:
            return RegisterResult(False, "账号已被占用")
        # Email uniqueness (only when an email is provided)
        if (
            email
            and self.db.query(UserShadow).filter(UserShadow.email == email).first() is not None
        ):
            return RegisterResult(False, "邮箱已被使用")

        if not validate_account_scope(self.db, scope_id):
            return RegisterResult(False, "目标范围不存在")

        from core.auth.edition import account_capacity_block_reason

        seat_block = account_capacity_block_reason(self.db)
        if seat_block:
            return RegisterResult(False, seat_block)

        user_id = f"user_{uuid.uuid4().hex[:16]}"
        try:
            shadow = UserShadow(
                user_id=user_id,
                user_center_id=user_id,
                username=username,
                email=email,
                avatar_url=None,
                extra_data={"auth_source": "local"},
                last_sync_at=utc_now(),
            )
            self.db.add(shadow)
            self.db.flush()

            self.local_repo.create(
                {
                    "user_id": user_id,
                    "password_hash": hash_password(password),
                    "nickname": nickname,
                    "real_name": (real_name or "").strip() or None,
                    "phone": (phone or "").strip() or None,
                    "status": status,
                    "invited_by_code": None,
                    "password_updated_at": utc_now(),
                }
            )

            add_account_to_scope(self.db, scope_id, user_id, scope_role)

            self.audit_repo.create(
                {
                    "user_id": user_id,
                    "action": "user.create_admin",
                    "resource_type": "user",
                    "resource_id": user_id,
                    "details": {
                        "created_by": actor or "config_admin",
                        "scope_id": scope_id,
                        "scope_role": scope_role if scope_id else None,
                    },
                    "status": "success",
                }
            )

            self.db.commit()
        except Exception as exc:  # noqa: BLE001
            self.db.rollback()
            return RegisterResult(False, f"创建失败：{exc}")

        return RegisterResult(
            ok=True,
            message="创建成功",
            user_id=user_id,
            user_info=self._build_user_info(user_id, username),
        )

    # ── Externally pushed account creation (OA / SSO server-side provisioning) ──
    def _unique_username(self, base: str) -> str:
        """Ensure username uniqueness: append a _1 / _2 … suffix on collision."""
        base = (base or "").strip() or "oa_user"
        candidate = base
        suffix = 0
        while (
            self.db.query(UserShadow).filter(UserShadow.username == candidate).first() is not None
        ):
            suffix += 1
            candidate = f"{base}_{suffix}"
        return candidate

    def get_or_create_external_account(
        self,
        *,
        external_id: str,
        username: Optional[str] = None,
        real_name: Optional[str] = None,
        source: str = "oa_sso",
    ) -> tuple[UserShadow, bool]:
        """Idempotently create a local account keyed by ``users_shadow.user_center_id`` (for external SSO/OA server-side push).

        First call creates users_shadow + local_users (random strong password) and returns
        ``(shadow, True)``; if it already exists, returns ``(shadow, False)`` directly,
        without touching the password or profile.

        Key differences from register / create_by_admin: uses the external ``external_id``
        as ``user_center_id`` (idempotency key); the account name defaults to the
        external_id itself (satisfying "account equals user id"); USERNAME_PATTERN is not
        applied (OA employee numbers are often long digit strings). The password is a
        cryptographically-random strong secret — OA users log in via redirect and never
        use it; it exists only to satisfy the account system and be unguessable.
        **The caller commits the transaction.**
        """
        external_id = (external_id or "").strip()
        if not external_id:
            raise ValueError("external_id is required")

        existing = self.user_repo.get_by_user_center_id(external_id)
        if existing is not None:
            return existing, False

        from core.auth.edition import AccountCapacityExceeded, account_capacity_block_reason

        block = account_capacity_block_reason(self.db)
        if block:
            raise AccountCapacityExceeded(block)

        final_username = self._unique_username((username or external_id).strip() or external_id)
        user_id = f"user_{uuid.uuid4().hex[:16]}"

        shadow = UserShadow(
            user_id=user_id,
            user_center_id=external_id,
            username=final_username,
            email=None,
            avatar_url=None,
            extra_data={"auth_source": source, "external_id": external_id},
            last_sync_at=utc_now(),
        )
        try:
            with self.db.begin_nested():
                self.db.add(shadow)
                self.db.flush()
        except IntegrityError:
            # 并发下另一个请求刚为同一个外部身份建好影子用户（users_shadow.user_center_id
            # 唯一）——复用它，不再建第二个账号。
            existing = self.user_repo.get_by_user_center_id(external_id)
            if existing is None:
                raise
            return existing, False

        self.local_repo.create(
            {
                "user_id": user_id,
                "password_hash": hash_password(secrets.token_urlsafe(24)),
                "nickname": (real_name or "").strip() or final_username,
                "real_name": (real_name or "").strip() or None,
                "phone": None,
                "status": "active",
                "invited_by_code": None,
                "password_updated_at": utc_now(),
            }
        )
        # Auditing is written uniformly by the caller (the OA login route's
        # auth.oa.login.success, with the account_created flag) — this method stays pure,
        # flush-only, and the caller commits to keep the transaction atomic.
        return shadow, True

    # ── Login ──────────────────────────────────────────────────
    def authenticate(self, identifier: str, password: str) -> LoginResult:
        """Log in. identifier can be an account name (username) or an email."""
        identifier = (identifier or "").strip()
        if not identifier or not password:
            return LoginResult(False, "账号或密码为空")

        # An identifier with @ takes the email branch; otherwise the account branch (falling back to email if the account branch misses)
        row = None
        if "@" in identifier:
            row = self.local_repo.get_by_email(identifier.lower())
        else:
            row = self.local_repo.get_by_username(identifier)
            if not row:
                row = self.local_repo.get_by_email(identifier.lower())

        if not row:
            return LoginResult(False, "账号或密码错误")
        local, shadow = row

        if local.status == "disabled":
            return LoginResult(False, "账号已被禁用")
        if local.status == "pending":
            return LoginResult(False, "账号待审核")

        if not verify_password(password, local.password_hash):
            return LoginResult(False, "账号或密码错误")

        return LoginResult(
            ok=True,
            message="登录成功",
            user_id=shadow.user_id,
            user_info=self._build_user_info(
                shadow.user_id, shadow.username, shadow=shadow, local=local
            ),
        )

    # ── Password change ────────────────────────────────────────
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

        local.password_hash = hash_password(new_password)
        local.password_updated_at = utc_now()
        local.updated_at = utc_now()
        if shadow is not None:
            meta = dict(shadow.extra_data or {})
            meta.pop("must_change_password", None)
            shadow.extra_data = meta
            shadow.updated_at = utc_now()
        self.db.commit()
        return LoginResult(True, "密码修改成功", user_id=user_id)

    def _build_user_info(
        self,
        user_id: str,
        username: str,
        shadow: Optional[UserShadow] = None,
        local: Optional[LocalUser] = None,
    ) -> Dict[str, Any]:
        shadow = shadow or self.user_repo.get_by_id(user_id)
        if local is None:
            local = self.local_repo.get(user_id)
        meta = dict(shadow.extra_data or {}) if shadow else {}
        return {
            "user_center_id": user_id,
            "username": username,
            "email": shadow.email if shadow else None,
            "avatar_url": shadow.avatar_url if shadow else None,
            "nickname": local.nickname if local else None,
            "real_name": local.real_name if local else None,
            "auth_source": "local",
            "must_change_password": bool(meta.get("must_change_password")),
            "onboarding_required": local_user_policy.ce_onboarding_required(meta),
            "teams": list_account_scopes(self.db, user_id),
        }

    # ── Admin profile edit ─────────────────────────────────────
    def update_by_admin(
        self,
        user_id: str,
        *,
        nickname: Optional[str] = None,
        email: Optional[str] = None,
        real_name: Optional[str] = None,
        phone: Optional[str] = None,
        actor: Optional[str] = None,
    ) -> LoginResult:
        """Edit a user's basic info from the Config console (local and external SSO users).

        A None field means leave unchanged; an empty string clears an optional field
        (email / real name / phone). The nickname of a local account cannot be cleared.
        The email is also a login identifier, so it is normalized to lower case and must
        stay unique. External users have no ``local_users`` row: their edits are stored
        in the shadow's ``admin_profile`` override, which also pins the email against
        the next SSO sync (see :mod:`core.auth.user_profile`).
        """
        from core.auth import user_profile

        shadow = self.user_repo.get_by_id(user_id)
        if not shadow:
            return LoginResult(False, "用户不存在")
        local = self.local_repo.get(user_id)
        current = user_profile.profile_fields(shadow, local)
        updates: Dict[str, Optional[str]] = {}

        if nickname is not None:
            nn = nickname.strip() or None
            if not nn and local is not None:
                return LoginResult(False, "用户名不能为空")
            if nn and len(nn) > 32:
                return LoginResult(False, "用户名长度不能超过 32 位")
            if nn != current["nickname"]:
                updates["nickname"] = nn
        if real_name is not None:
            rn = real_name.strip() or None
            if rn and len(rn) > 64:
                return LoginResult(False, "真实姓名长度不能超过 64 位")
            if rn != current["real_name"]:
                updates["real_name"] = rn
        if phone is not None:
            ph = phone.strip() or None
            if ph and len(ph) > 32:
                return LoginResult(False, "联系方式长度不能超过 32 位")
            if ph != current["phone"]:
                updates["phone"] = ph
        new_email: Optional[str] = None
        email_changed = False
        if email is not None:
            new_email = email.strip().lower() or None
            if new_email and not local_users_constants.EMAIL_PATTERN.match(new_email):
                return LoginResult(False, "邮箱格式不正确")
            if new_email != shadow.email:
                if new_email and (
                    self.db.query(UserShadow)
                    .filter(UserShadow.email == new_email, UserShadow.user_id != user_id)
                    .first()
                    is not None
                ):
                    return LoginResult(False, "邮箱已被使用")
                email_changed = True

        if not updates and not email_changed:
            return LoginResult(True, "未作修改", user_id=user_id)

        if local is not None:
            for field, value in updates.items():
                setattr(local, field, value)
            local.updated_at = utc_now()
        else:
            meta = dict(shadow.extra_data or {})
            override = user_profile.admin_profile(meta)
            override.update(updates)
            if email_changed:
                override["email"] = new_email
            meta[user_profile.ADMIN_PROFILE_KEY] = override
            shadow.extra_data = meta
        if email_changed:
            shadow.email = new_email
        shadow.updated_at = utc_now()

        changed = list(updates) + (["email"] if email_changed else [])
        try:
            self.audit_repo.create(
                {
                    "user_id": user_id,
                    "action": "user.update_admin",
                    "resource_type": "user",
                    "resource_id": user_id,
                    "details": {"updated_by": actor or "config_admin", "fields": changed},
                    "status": "success",
                }
            )
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            return LoginResult(False, "邮箱已被使用")
        return LoginResult(True, "已更新", user_id=user_id)

    # ── Profile update ─────────────────────────────────────────
    def update_profile(
        self,
        user_id: str,
        *,
        nickname: Optional[str] = None,
        real_name: Optional[str] = None,
        phone: Optional[str] = None,
    ) -> LoginResult:
        """Update the editable profile fields of a local account. A None field means leave unchanged."""
        local = self.local_repo.get(user_id)
        if not local:
            return LoginResult(False, "账号不存在")

        if nickname is not None:
            nickname = nickname.strip()
            if not nickname:
                return LoginResult(False, "用户名不能为空")
            if len(nickname) > 32:
                return LoginResult(False, "用户名长度不能超过 32 位")
            local.nickname = nickname
        if real_name is not None:
            rn = real_name.strip()
            local.real_name = rn or None
        if phone is not None:
            ph = phone.strip()
            local.phone = ph or None

        local.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(local)

        shadow = self.user_repo.get_by_id(user_id)
        return LoginResult(
            ok=True,
            message="已更新",
            user_id=user_id,
            user_info=self._build_user_info(
                user_id, shadow.username if shadow else "", shadow=shadow, local=local
            ),
        )

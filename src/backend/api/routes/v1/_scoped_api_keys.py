"""Shared CRUD helpers for scoped (agent / project) API-key routes."""

from __future__ import annotations

from typing import Optional

from core.foundation.auth.capabilities import resolve_user_capabilities
from core.foundation.auth.constants import API_KEY_ALLOWED_EXPIRY_DAYS
from core.foundation.auth.scoped_access.api_keys import ApiKeyService
from core.foundation.db.threads import run_in_session
from core.foundation.infra.responses import created_response, success_response
from fastapi import HTTPException, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session


class ScopedApiKeyCreateRequest(BaseModel):
    name: str = Field("API Key", min_length=1, max_length=128)
    expires_in_days: Optional[int] = None

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("name cannot be blank")
        return value

    @field_validator("expires_in_days")
    @classmethod
    def valid_expiry(cls, value):
        if value is not None and value not in API_KEY_ALLOWED_EXPIRY_DAYS:
            raise ValueError("expires_in_days must be 7, 30, 90, 180 or 365")
        return value


class ScopedApiKeyToggleRequest(BaseModel):
    enabled: bool


def require_api_key_capability(
    db: Session, user_id: str, *, resolve_capabilities=resolve_user_capabilities
) -> None:
    if not resolve_capabilities(db, user_id)["can_use_api_key"]:
        raise HTTPException(
            status_code=403,
            detail={"code": "api_key_disabled", "message": "管理员未开放 API-Key 功能"},
        )


def api_key_fields(row, *, plaintext=None) -> dict:
    return {
        "name": row.name,
        "key_prefix": row.key_prefix,
        "enabled": row.enabled,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        # Older keys were stored without ciphertext: the frontend then hides "Copy".
        "revealable": bool(row.key_enc),
        # Only create/reveal return the plaintext; it is None in listings.
        "api_key": plaintext,
    }


def scoped_key_dto(row, *, scope_field: str, plaintext=None) -> dict:
    return {
        "id": row.id,
        scope_field: getattr(row, scope_field),
        **api_key_fields(row, plaintext=plaintext),
    }


def find_scoped_key(db: Session, user_id: str, key_id: str, **scope_kw):
    row = ApiKeyService(db).get_key(user_id, key_id, **scope_kw)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "api_key_not_found"})
    return row


def list_scoped_keys(db: Session, user_id: str, *, scope_field: str, **scope_kw):
    rows = ApiKeyService(db).list_keys(user_id, **scope_kw)
    return success_response(data={"items": [scoped_key_dto(r, scope_field=scope_field) for r in rows]})


def create_scoped_key(
    db: Session, user_id: str, body: ScopedApiKeyCreateRequest, response: Response, *, scope_field: str, **scope_kw
):
    response.headers["Cache-Control"] = "no-store"
    row, raw = ApiKeyService(db).create_key(user_id, body.name, body.expires_in_days, **scope_kw)
    return created_response(data=scoped_key_dto(row, scope_field=scope_field, plaintext=raw))


def reveal_scoped_key(
    db: Session, user_id: str, key_id: str, response: Response, *, scope_field: str, **scope_kw
):
    from core.foundation.infra.crypto import decrypt_secret

    response.headers["Cache-Control"] = "no-store"
    row = find_scoped_key(db, user_id, key_id, **scope_kw)
    raw = decrypt_secret(row.key_enc) if row.key_enc else None
    if not raw:
        raise HTTPException(
            status_code=410,
            detail={
                "code": "api_key_not_revealable",
                "message": "该密钥无法再次复制，请撤销后重新申请",
            },
        )
    return success_response(data=scoped_key_dto(row, scope_field=scope_field, plaintext=raw))


async def toggle_scoped_key(
    user_id: str, key_id: str, enabled: bool, *, scope_field: str, **scope_kw
):
    def _toggle(db):
        find_scoped_key(db, user_id, key_id, **scope_kw)
        return scoped_key_dto(
            ApiKeyService(db).set_enabled(user_id, key_id, enabled, **scope_kw),
            scope_field=scope_field,
        )

    data = await run_in_session(_toggle)
    if not enabled:
        from core.foundation.auth.scoped_access.api_key_runs import stop_cancelled_key_workers

        await stop_cancelled_key_workers(key_id, user_id)
    return success_response(data=data)


async def revoke_scoped_key(user_id: str, key_id: str, **scope_kw):
    def _revoke(db):
        find_scoped_key(db, user_id, key_id, **scope_kw)
        ApiKeyService(db).revoke_key(user_id, key_id, **scope_kw)

    await run_in_session(_revoke)
    from core.foundation.auth.scoped_access.api_key_runs import stop_cancelled_key_workers

    await stop_cancelled_key_workers(key_id, user_id)
    return success_response(data={"id": key_id, "revoked": True})

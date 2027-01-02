"""Repository layer for model_providers and model_role_assignments."""

from __future__ import annotations

import uuid
from typing import Optional

from sqlalchemy.orm import Session, joinedload

from core.foundation.db.revisions.model_config_revision import bump_revision
from core.foundation.db.models import ModelProvider, ModelRoleAssignment
from core.foundation.infra.time import utc_now
from core.models.constants import ROLE_DEFINITIONS
from core.models.providers.registry import get_spec
from core.models.thinking.reasoning_effort import ordered_reasoning_config, validate_reasoning_config

_IMPORT_UPDATE_FIELDS = (
    "display_name", "provider_type", "provider", "base_url", "api_key",
    "model_name", "gateway_group", "weight", "priority", "extra_config", "is_active",
)


def _secret_keys(provider_name: str) -> set[str]:
    return {f.key for f in get_spec(provider_name).fields if f.secret}


def role_required_capability(role_key: str) -> Optional[str]:
    """Return the extra_config capability required by a role, or None."""
    return (ROLE_DEFINITIONS.get(role_key) or {}).get("requires")


def provider_has_capability(provider: ModelProvider, capability: str) -> bool:
    """Return whether the provider declares a capability flag in extra_config."""
    return not capability or bool((provider.extra_config or {}).get(capability))


def list_providers(db: Session) -> list[ModelProvider]:
    return db.query(ModelProvider).order_by(ModelProvider.created_at.desc()).all()


def get_provider(db: Session, provider_id: str, *, lock: bool = False) -> Optional[ModelProvider]:
    """``lock`` holds the row until the transaction ends and re-reads it, for a read-then-write."""
    query = db.query(ModelProvider).filter(ModelProvider.provider_id == provider_id)
    return (query.with_for_update().populate_existing() if lock else query).first()


def get_active_role_provider(
    db: Session, role_key: str, *, provider_type: str | None = None,
) -> Optional[ModelProvider]:
    """Return the active provider assigned to a role, optionally enforcing its type."""
    query = (
        db.query(ModelProvider)
        .join(ModelRoleAssignment, ModelRoleAssignment.provider_id == ModelProvider.provider_id)
        .filter(ModelRoleAssignment.role_key == role_key, ModelProvider.is_active.is_(True))
    )
    if provider_type:
        query = query.filter(ModelProvider.provider_type == provider_type)
    return query.first()


def create_provider(
    db: Session, *, display_name: str, provider_type: str, base_url: str, api_key: str, model_name: str,
    provider: str = "openai_compatible", gateway_group: str | None = None,
    weight: int = 1, priority: int = 0, extra_config: dict | None = None, is_active: bool = True,
) -> ModelProvider:
    row = ModelProvider(
        provider_id=str(uuid.uuid4()), display_name=display_name, provider_type=provider_type,
        provider=provider, base_url=base_url, api_key=api_key, model_name=model_name,
        gateway_group=gateway_group or None, weight=weight, priority=priority,
        extra_config=ordered_reasoning_config(extra_config or {}), is_active=is_active,
    )
    db.add(row)
    bump_revision(db)
    db.commit()
    db.refresh(row)
    return row


def update_provider(db: Session, provider_id: str, **fields) -> Optional[ModelProvider]:
    provider = get_provider(db, provider_id)
    if provider is None:
        return None
    if fields.get("extra_config"):
        fields["extra_config"] = ordered_reasoning_config(fields["extra_config"])
    for key, val in fields.items():
        if val is not None and hasattr(provider, key):
            setattr(provider, key, val)
    provider.updated_at = utc_now()
    bump_revision(db)
    db.commit()
    db.refresh(provider)
    return provider


def delete_provider(db: Session, provider_id: str) -> bool:
    """Delete provider. Returns False if not found."""
    if (provider := get_provider(db, provider_id)) is None:
        return False
    db.delete(provider)
    bump_revision(db)
    db.commit()
    return True


def provider_is_referenced(db: Session, provider_id: str) -> list[str]:
    """Return active role_keys referencing this provider (ignoring retired roles)."""
    rows = db.query(ModelRoleAssignment.role_key).filter(ModelRoleAssignment.provider_id == provider_id).all()
    return [r.role_key for r in rows if r.role_key in ROLE_DEFINITIONS]


def set_provider_test_result(db: Session, provider_id: str, success: bool) -> None:
    if (provider := get_provider(db, provider_id)) is None:
        return
    provider.last_tested_at = utc_now()
    provider.last_test_status = "success" if success else "failure"
    db.commit()


def list_role_assignments(db: Session) -> list[dict]:
    """Return all roles (including unassigned) with their provider info."""
    assignment_map = {
        a.role_key: a
        for a in db.query(ModelRoleAssignment).options(joinedload(ModelRoleAssignment.provider)).all()
    }
    result = []
    for role_key, role_def in ROLE_DEFINITIONS.items():
        a = assignment_map.get(role_key)
        has_provider = bool(a and a.provider)
        result.append({
            "role_key": role_key,
            "label": role_def["label"],
            "required_type": role_def["type"],
            "requires_capability": role_def.get("requires"),
            "provider_id": a.provider_id if has_provider else None,
            "provider_name": a.provider.display_name if has_provider else None,
            "model_name": a.provider.model_name if has_provider else None,
            "updated_at": a.updated_at.isoformat() if has_provider and a.updated_at else None,
            "updated_by": a.updated_by if has_provider else None,
        })
    return result


def assign_role(db: Session, role_key: str, provider_id: str, updated_by: str = "admin") -> bool:
    """Assign a provider to a role. Returns False if role_key invalid or provider not found."""
    if role_key not in ROLE_DEFINITIONS or get_provider(db, provider_id) is None:
        return False
    existing = db.query(ModelRoleAssignment).filter(ModelRoleAssignment.role_key == role_key).first()
    if existing:
        existing.provider_id = provider_id
        existing.updated_at = utc_now()
        existing.updated_by = updated_by
    else:
        db.add(ModelRoleAssignment(role_key=role_key, provider_id=provider_id, updated_at=utc_now(), updated_by=updated_by))
    bump_revision(db)
    db.commit()
    return True


def unassign_role(db: Session, role_key: str) -> bool:
    row = db.query(ModelRoleAssignment).filter(ModelRoleAssignment.role_key == role_key).first()
    if row is None:
        return False
    db.delete(row)
    bump_revision(db)
    db.commit()
    return True


def export_all(db: Session) -> dict:
    """Export model settings and role assignments without credentials."""
    return {
        "providers": [
            {
                "provider_id": p.provider_id,
                "display_name": p.display_name,
                "provider_type": p.provider_type,
                "provider": getattr(p, "provider", "openai_compatible"),
                "base_url": p.base_url,
                "model_name": p.model_name,
                "gateway_group": getattr(p, "gateway_group", None),
                "weight": getattr(p, "weight", 1),
                "priority": getattr(p, "priority", 0),
                "extra_config": {k: v for k, v in (p.extra_config or {}).items() if k not in _secret_keys(p.provider)},
                "is_active": p.is_active,
            }
            for p in list_providers(db)
        ],
        "role_assignments": [
            {"role_key": a.role_key, "provider_id": a.provider_id}
            for a in db.query(ModelRoleAssignment).all()
        ],
    }


def _validate_import_graph(db: Session, data: dict, overwrite: bool) -> None:
    """Check the model/role graph an import would leave behind, before it changes any row."""
    providers = {
        row.provider_id: {
            "provider_type": row.provider_type,
            "provider": row.provider,
            "extra_config": row.extra_config or {},
        }
        for row in db.query(ModelProvider).all()
    }
    for row in data.get("providers", []):
        key = row.get("provider_id")
        if not key:
            raise ValueError("模型配置缺少 provider_id")
        if key in providers and not overwrite:
            continue
        value = providers[key] = {**providers.get(key, {}), **row}
        if value.get("provider_type") not in get_spec(value.get("provider")).supports_types:
            raise ValueError("模型用途与所选协议不匹配")
        if error := validate_reasoning_config(value.get("extra_config") or {}):
            raise ValueError(error)
    roles = {row.role_key: row.provider_id for row in db.query(ModelRoleAssignment).all()}
    roles.update(
        {
            row["role_key"]: row["provider_id"]
            for row in data.get("role_assignments", [])
            if row.get("role_key") in ROLE_DEFINITIONS
        }
    )
    for key, provider_id in roles.items():
        if key not in ROLE_DEFINITIONS:
            continue
        provider = providers.get(provider_id)
        definition = ROLE_DEFINITIONS[key]
        if not provider or provider.get("provider_type") != definition["type"]:
            raise ValueError(f"模型类型与角色不匹配：{key}")
        required = definition.get("requires")
        if required and not (provider.get("extra_config") or {}).get(required):
            raise ValueError(f"模型缺少角色所需能力：{key}")


def import_all(db: Session, data: dict, overwrite: bool = True) -> dict:
    """Import providers + role assignments; re-importing identical topology is a no-op."""
    _validate_import_graph(db, data, overwrite)
    imported_providers = imported_roles = 0
    changed = False

    for p in data.get("providers", []):
        existing = get_provider(db, p["provider_id"])
        if existing and not overwrite:
            continue
        if existing:
            row_changed = False
            for key in _IMPORT_UPDATE_FIELDS:
                if key not in p:
                    continue
                value = p[key]
                if key == "extra_config":
                    secrets = _secret_keys(existing.provider)
                    value = {**{k: v for k, v in (existing.extra_config or {}).items() if k in secrets}, **ordered_reasoning_config(value or {})}
                if getattr(existing, key) != value:
                    setattr(existing, key, value)
                    row_changed = True
            if row_changed:
                existing.updated_at = utc_now()
                changed = True
        else:
            changed = True
            db.add(ModelProvider(
                provider_id=p["provider_id"], display_name=p["display_name"], provider_type=p["provider_type"],
                provider=p.get("provider", "openai_compatible"), base_url=p["base_url"],
                api_key=p.get("api_key", ""), model_name=p["model_name"],
                gateway_group=p.get("gateway_group") or None, weight=p.get("weight", 1),
                priority=p.get("priority", 0), extra_config=ordered_reasoning_config(p.get("extra_config") or {}),
                is_active=p.get("is_active", True),
            ))
        imported_providers += 1

    db.flush()

    for a in data.get("role_assignments", []):
        role_key = a["role_key"]
        if role_key not in ROLE_DEFINITIONS:
            continue
        existing = db.query(ModelRoleAssignment).filter(ModelRoleAssignment.role_key == role_key).first()
        if existing:
            if existing.provider_id != a["provider_id"]:
                existing.provider_id = a["provider_id"]
                existing.updated_at = utc_now()
                existing.updated_by = "import"
                changed = True
        else:
            changed = True
            db.add(ModelRoleAssignment(role_key=role_key, provider_id=a["provider_id"], updated_by="import"))
        imported_roles += 1

    if not changed:
        db.rollback()
        return {"imported_providers": imported_providers, "imported_roles": imported_roles, "changed": False}
    bump_revision(db)
    db.commit()
    return {"imported_providers": imported_providers, "imported_roles": imported_roles, "changed": True}

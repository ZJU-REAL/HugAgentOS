"""User-facing chat model selection helpers."""

from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from core.foundation.db.models import ModelProvider, ModelRoleAssignment
from core.models.config import ModelConfigService
from core.models.thinking.reasoning_effort import reasoning_capabilities


def resolve_effective_chat_model_name(
    provider_id: Optional[str] = None,
    *,
    role_key: str = "main_agent",
    fallback_model_name: Optional[str] = None,
) -> Optional[str]:
    """Return the actual upstream model name used by the chat runtime."""
    svc = ModelConfigService.get_instance()
    if (pid := (provider_id or "").strip()) and (selected := svc.resolve_provider(pid)):
        return selected.model_name
    role = (role_key or "main_agent").strip() or "main_agent"
    if resolved := svc.resolve(role):
        return resolved.model_name
    if role != "main_agent" and (main := svc.resolve("main_agent")):
        return main.model_name
    return (fallback_model_name or "").strip() or None


def list_user_selectable_models(db: Session) -> list[dict]:
    """List non-secret active chat model providers for the user dropdown."""
    main = db.query(ModelRoleAssignment).filter(ModelRoleAssignment.role_key == "main_agent").first()
    default_pid = main.provider_id if main else None
    rows = (
        db.query(ModelProvider)
        .filter(ModelProvider.provider_type == "chat", ModelProvider.is_active == True)  # noqa: E712
        .order_by(ModelProvider.display_name.asc(), ModelProvider.created_at.desc())
        .all()
    )
    return [
        {
            "provider_id": r.provider_id,
            "display_name": r.display_name,
            "model_name": r.model_name,
            "provider": getattr(r, "provider", None) or "openai_compatible",
            "is_default": r.provider_id == default_pid,
            **reasoning_capabilities(r.extra_config),
            "context_length": int((r.extra_config or {}).get("context_length") or 0),
        }
        for r in rows
    ]

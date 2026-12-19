"""Credential-free model topology and cloud model gateway authorization."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from core.db.engine import SessionLocal
from core.db.models import ModelProvider, ModelRoleAssignment
from features.desktop.capability.credentials import CapabilityContentRejected
from core.capabilities.manifest_protocol import canonical_hash
from features.desktop.capability.security import _guard_value, _known_cloud_secrets

logger = logging.getLogger(__name__)

# ── 模型清单 / 网关目标（云端真实凭据永不离开本进程） ─────────────────────

_MODEL_PATHS = {"chat": "chat/completions", "embedding": "embeddings", "reranker": "rerank"}

def _upstream_model_path(provider: ModelProvider) -> Optional[str]:
    provider_type = str(provider.provider_type or "")
    if provider_type != "chat":
        return _MODEL_PATHS.get(provider_type)
    from core.models.chat_models import wants_responses
    from core.models.constants import PROTOCOL_RESPONSES
    from core.models.providers.registry import get_spec
    spec = get_spec(getattr(provider, "provider", None) or "openai_compatible")
    protocol = (provider.extra_config or {}).get("api_protocol")
    if wants_responses(spec, protocol):
        return PROTOCOL_RESPONSES
    return _MODEL_PATHS["chat"]

_SENSITIVE_EXTRA_KEY_PARTS = ("api_key", "access_key", "private_key", "secret", "password", "credential", "token",)

def _model_is_gateway_compatible(provider: ModelProvider) -> bool:
    from core.models.providers.registry import get_spec
    provider_id = getattr(provider, "provider", None) or "openai_compatible"
    spec = get_spec(provider_id)
    return spec.engine == "openai" and spec.id != "azure_openai" and provider.provider_type != "audio"

def _sanitize_model_extra(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: Dict[str, Any] = {}
        for key, item in value.items():
            normalized = str(key).strip().lower()
            if any(part in normalized for part in _SENSITIVE_EXTRA_KEY_PARTS):
                continue
            cleaned[str(key)] = _sanitize_model_extra(item)
        return cleaned
    if isinstance(value, list):
        return [_sanitize_model_extra(item) for item in value]
    return value

def build_user_model_manifest(user_id: str) -> Dict[str, Any]:
    """返回可安全下发桌面的模型拓扑，不含上游 URL 或任何密钥。"""
    # 用户身份已由 capability token 验证；模型拓扑是全局配置。凭据集合按用户读取，
    # 与出口守卫使用同一来源。
    secrets = _known_cloud_secrets(user_id)
    with SessionLocal() as db:
        providers = db.query(ModelProvider).order_by(ModelProvider.created_at.desc()).all()
        assignments = db.query(ModelRoleAssignment).all()
        rows = []
        withheld = []
        for p in providers:
            row = {
                "provider_id": p.provider_id,
                "display_name": p.display_name,
                "provider_type": p.provider_type,
                "provider": getattr(p, "provider", None) or "openai_compatible",
                "model_name": p.model_name,
                "gateway_group": getattr(p, "gateway_group", None),
                "weight": getattr(p, "weight", 1),
                "priority": getattr(p, "priority", 0),
                "extra_config": _sanitize_model_extra(p.extra_config or {}),
                "is_active": bool(p.is_active and _model_is_gateway_compatible(p)),
            }
            collisions = _credential_collisions(row, secrets)
            if collisions:
                # 某个公开字段（如 model_name）与一条已配置的凭据字面相同：下发它就等于
                # 泄漏凭据。只扣留这一条并点名字段，其余模型照常下发；管理员据此改配置。
                withheld.append({"provider_id": p.provider_id, "fields": collisions})
                logger.warning(
                    "[desktop-capability] model provider withheld from manifest: "
                    "provider_id=%s fields=%s collide with a configured credential",
                    p.provider_id,
                    collisions,
                )
                continue
            rows.append(row)
        provider_ids = {row["provider_id"] for row in rows}
        role_rows = [
            {"role_key": a.role_key, "provider_id": a.provider_id}
            for a in assignments
            if a.provider_id in provider_ids
        ]
    manifest = {"version": 1, "providers": rows, "role_assignments": role_rows}
    if withheld:
        manifest["withheld"] = withheld
    manifest["revision"] = canonical_hash(manifest)
    return manifest

def _credential_collisions(row: Dict[str, Any], secrets: set[str]) -> List[str]:
    fields: List[str] = []
    for field, value in row.items():
        try:
            _guard_value(value, secrets)
        except CapabilityContentRejected:
            fields.append(field)
    return fields

def _model_provider_allowed(db, user_id: str, provider: ModelProvider) -> bool:  # noqa: ANN001
    assigned = (db.query(ModelRoleAssignment).filter(ModelRoleAssignment.provider_id == provider.provider_id).first())
    if assigned is not None:
        return True
    if provider.provider_type != "chat":
        return False
    from core.auth.model_selection import user_can_switch_model
    return user_can_switch_model(db, str(user_id))

def resolve_model_gateway_target(user_id: str, provider_id: str) -> Optional[dict]:
    """解析并授权一个模型上游目标；未授权/不兼容统一返回 None。"""
    pid = str(provider_id or "").strip()
    if not pid:
        return None
    with SessionLocal() as db:
        provider = (
            db.query(ModelProvider)
            .filter(
                ModelProvider.provider_id == pid,
                ModelProvider.is_active == True,  # noqa: E712
            )
            .first()
        )
        if provider is None or not _model_is_gateway_compatible(provider):
            return None
        path = _upstream_model_path(provider)
        base_url = str(provider.base_url or "").strip().rstrip("/")
        if not path or not base_url or not _model_provider_allowed(db, user_id, provider):
            return None
        return {
            "url": f"{base_url}/{path}",
            "api_key": str(provider.api_key or ""),
            "model_name": str(provider.model_name or ""),
            "provider_type": str(provider.provider_type),
            "path": path,
        }

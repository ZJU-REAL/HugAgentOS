"""Model management API routes (providers, roles, connectivity tests, export/import)."""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.deps import require_config, require_system_settings
from api.routes.v1.model_reasoning import router as reasoning_router
from core.auth.backend import UserContext, require_auth
from core.auth.model_selection import user_can_switch_model
from core.config.settings import settings
from core.db.engine import get_db
from core.db.threads import run_in_session
from core.models.embedding_facts import autofill_embedding_facts, settle_saved_embedding_facts
from core.infra.responses import success_response
from core.models.config import ModelConfigService
from core.models.constants import ROLE_DEFINITIONS
from core.models.repository import (
    assign_role, create_provider, delete_provider, export_all, get_provider, import_all,
    list_providers, list_role_assignments, provider_has_capability, provider_is_referenced,
    role_required_capability, set_provider_test_result, unassign_role, update_provider,
)
from core.models.selection import list_user_selectable_models

router = APIRouter(prefix="/v1/models", tags=["Models"])
logger = logging.getLogger(__name__)
router.include_router(reasoning_router)


# ── Request / response schemas ────────────────────────────────────────────────


class _ProviderConnBase(BaseModel):
    provider: str = "openai_compatible"
    base_url: str = ""
    api_key: str = ""
    model_name: str


class TestConnectionRequest(_ProviderConnBase):
    """For testing a provider config that hasn't been saved yet."""
    provider_type: str = Field(..., pattern="^(chat|embedding|reranker|audio)$")
    extra_config: Dict[str, Any] = Field(default_factory=dict)


class ProviderCreateRequest(TestConnectionRequest):
    display_name: str
    is_active: bool = True
    gateway_group: Optional[str] = None
    weight: int = Field(1, ge=1)
    priority: int = Field(0, ge=0)
    input_price: Optional[float] = Field(None, ge=0)
    output_price: Optional[float] = Field(None, ge=0)
    currency: Optional[str] = None


class ProviderUpdateRequest(BaseModel):
    display_name: Optional[str] = None
    provider_type: Optional[str] = None
    provider: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model_name: Optional[str] = None
    extra_config: Optional[Dict[str, Any]] = None
    is_active: Optional[bool] = None
    gateway_group: Optional[str] = None
    weight: Optional[int] = Field(None, ge=1)
    priority: Optional[int] = Field(None, ge=0)
    input_price: Optional[float] = Field(None, ge=0)
    output_price: Optional[float] = Field(None, ge=0)
    currency: Optional[str] = None


class DetectContextRequest(_ProviderConnBase):
    """Ask the backend to discover a model's real context window before saving."""
    provider_type: str = "chat"
    allow_error_probe: bool = True
    provider_id: Optional[str] = None


class RoleAssignRequest(BaseModel):
    provider_id: str


class ImportRequest(BaseModel):
    providers: List[Dict[str, Any]] = Field(default_factory=list)
    role_assignments: List[Dict[str, Any]] = Field(default_factory=list)
    overwrite: bool = True


# ── Helpers ───────────────────────────────────────────────────────────────────


def _invalidate_model_caches() -> None:
    """Reset runtime singletons built from model config (e.g. mem0 client)."""
    try:
        from core.memory import service as memory_service
        memory_service.reset_runtime()
    except Exception as exc:
        logger.warning("[models] memory runtime reset failed (ignored): %s", exc)


def _mask_api_key(key: str) -> str:
    return "****" if not key or len(key) <= 8 else key[:4] + "****" + key[-4:]


def _provider_to_dict(p, pricing=None) -> dict:
    return {
        "provider_id": p.provider_id, "display_name": p.display_name, "provider_type": p.provider_type,
        "provider": getattr(p, "provider", "openai_compatible"), "base_url": p.base_url,
        "api_key": _mask_api_key(p.api_key), "model_name": p.model_name,
        "extra_config": p.extra_config or {}, "is_active": p.is_active,
        "gateway_group": getattr(p, "gateway_group", None) or None,
        "weight": getattr(p, "weight", 1) or 1, "priority": getattr(p, "priority", 0) or 0,
        "input_price": float(pricing.input_price) if pricing else None,
        "output_price": float(pricing.output_price) if pricing else None,
        "currency": pricing.currency if pricing else "CNY",
        "last_tested_at": p.last_tested_at.isoformat() if p.last_tested_at else None,
        "last_test_status": p.last_test_status,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "updated_at": p.updated_at.isoformat() if p.updated_at else None,
    }


def _pricing_enabled() -> bool:
    return settings.edition.edition != "ce"


def _pricing_map(db) -> dict:
    if not _pricing_enabled():
        return {}
    from core.db.models import ModelPricing
    return {r.model_name: r for r in db.query(ModelPricing).all()}


def _get_pricing(db, model_name: str):
    if not _pricing_enabled():
        return None
    from core.db.models import ModelPricing
    return db.query(ModelPricing).filter(ModelPricing.model_name == model_name).first()


def _upsert_pricing(
    db, *, model_name: str, input_price: Optional[float] = None,
    output_price: Optional[float] = None, currency: Optional[str] = None,
    display_name: Optional[str] = None,
) -> None:
    if not _pricing_enabled():
        return
    from core.db.models import ModelPricing

    row = db.query(ModelPricing).filter(ModelPricing.model_name == model_name).first()
    if row is None:
        db.add(ModelPricing(
            pricing_id=f"mp_{uuid.uuid4().hex[:16]}", model_name=model_name, display_name=display_name,
            input_price=input_price or 0, output_price=output_price or 0, currency=currency or "CNY",
        ))
    else:
        for attr, val in (("input_price", input_price), ("output_price", output_price), ("currency", currency)):
            if val is not None:
                setattr(row, attr, val)
        if display_name and not row.display_name:
            row.display_name = display_name
    db.commit()


def _normalize_base_url(base_url: str) -> str:
    return (base_url or "").strip().rstrip("/")


async def _validate_provider_config(
    base_url: str, api_key: str, model_name: str, provider_type: str,
    provider: str = "openai_compatible", extra_config: Optional[dict] = None,
) -> None:
    normalized_url = _normalize_base_url(base_url)
    if provider_type == "audio" and not normalized_url:
        return
    result = await _test_connection(provider, provider_type, normalized_url, api_key, model_name, extra_config or {})
    if not result["success"]:
        raise HTTPException(
            status_code=400,
            detail=f"模型连通性验证失败：{result['error']}。请检查配置（URL / 令牌 / 模型名 / 厂商凭据）是否正确。",
        )


async def _autofill_context_length(
    provider: str, provider_type: str, base_url: str, api_key: str, model_name: str, extra_config: Optional[dict],
) -> None:
    """Fill an empty ``context_length`` in place by asking the upstream, on save."""
    if not isinstance(extra_config, dict) or provider_type != "chat":
        return
    if extra_config.get("context_length"):
        extra_config.pop("context_length_source", None)
        return
    extra_config.pop("context_length_source", None)
    from core.models.providers.context_probe import discover_context_length

    result = await discover_context_length(
        provider=provider, base_url=base_url, api_key=api_key, model_name=model_name, allow_error_probe=False,
    )
    if not result.found:
        logger.info("[models] context_length auto-detect found nothing for %s: %s", model_name, "; ".join(result.notes))
        return
    extra_config["context_length"] = result.context_length
    extra_config["context_length_source"] = result.source
    logger.info("[models] context_length auto-detected for %s: %d (%s)", model_name, result.context_length, result.detail)


async def _autofill_api_protocol(
    provider: str, provider_type: str, base_url: str, api_key: str, model_name: str, extra_config: Optional[dict],
) -> None:
    """Record which OpenAI wire protocol this endpoint speaks, on save."""
    if not isinstance(extra_config, dict) or provider_type != "chat":
        return
    from core.models.providers.registry import get_spec

    if not get_spec(provider).speaks_responses:
        return
    if extra_config.get("api_protocol"):
        extra_config.pop("api_protocol_source", None)
        return
    extra_config.pop("api_protocol_source", None)
    from core.models.constants import PROBE_VERSION
    from core.models.providers.protocol_probe import detect_api_protocol

    result = await detect_api_protocol(base_url=base_url, api_key=api_key, model_name=model_name)
    if not result.found:
        logger.info("[models] api_protocol probe inconclusive for %s: %s", model_name, "; ".join(result.notes))
        return
    extra_config["api_protocol"] = result.protocol
    extra_config["api_protocol_source"] = "probe"
    extra_config["api_protocol_probe_version"] = PROBE_VERSION
    logger.info("[models] api_protocol auto-detected for %s: %s (HTTP %s)", model_name, result.protocol, result.status_code)


async def _autofill_endpoint_facts(
    provider: str,
    provider_type: str,
    base_url: str,
    api_key: str,
    model_name: str,
    extra_config: Optional[dict],
) -> None:
    """Probe what saving records about an endpoint: context window, wire protocol, thinking
    field and how to turn thinking off.

    The context window is independent and runs alongside. The thinking field (probed only
    for endpoints driven over ``/chat/completions``) and the thinking-off control (probed on
    the endpoint's own wire) both depend on the protocol, so they wait for it.
    """

    async def _protocol_then_reasoning_field() -> None:
        await _autofill_api_protocol(
            provider, provider_type, base_url, api_key, model_name, extra_config
        )
        if isinstance(extra_config, dict) and provider_type == "chat":
            from core.models.reasoning_fields import autofill_reasoning_field
            from core.models.thinking_off import autofill_thinking_off

            facts = dict(
                provider=provider,
                base_url=base_url,
                api_key=api_key,
                model_name=model_name,
                extra=extra_config,
            )
            await asyncio.gather(
                autofill_reasoning_field(**facts), autofill_thinking_off(**facts)
            )

    await asyncio.gather(
        _autofill_context_length(
            provider, provider_type, base_url, api_key, model_name, extra_config
        ),
        _protocol_then_reasoning_field(),
    )


async def _http_ping(url: str, headers: dict, payload: dict, timeout: int = 15) -> dict:
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, headers=headers, json=payload)
        latency = int((time.monotonic() - start) * 1000)
        if resp.status_code == 200:
            return {"success": True, "latency_ms": latency, "error": None}
        return {"success": False, "latency_ms": latency, "error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
    except Exception as exc:
        return {"success": False, "latency_ms": int((time.monotonic() - start) * 1000), "error": str(exc)}


async def _ping_openai_compat(provider_type: str, base_url: str, api_key: str, model_name: str) -> dict:
    base_url = base_url.rstrip("/")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    probes = {
        "chat": ("/chat/completions", {"model": model_name, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5, "stream": True}),
        "embedding": ("/embeddings", {"model": model_name, "input": "test"}),
        "reranker": ("/rerank", {"model": model_name, "query": "test", "documents": ["a", "b"]}),
    }
    if provider_type not in probes:
        return {"success": False, "latency_ms": 0, "error": f"Unknown type: {provider_type}"}
    path, payload = probes[provider_type]
    return await _http_ping(f"{base_url}{path}", headers, payload)


async def _ping_azure(base_url: str, api_key: str, extra: dict) -> dict:
    deployment, api_version = (extra or {}).get("deployment", ""), (extra or {}).get("api_version", "")
    if not deployment or not api_version:
        return {"success": False, "latency_ms": 0, "error": "Azure 需要 deployment 与 api_version"}
    url = f"{base_url.rstrip('/')}/openai/deployments/{deployment}/chat/completions?api-version={api_version}"
    return await _http_ping(
        url, {"Content-Type": "application/json", "api-key": api_key},
        {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 5},
    )


async def _ping_via_model(provider: str, base_url: str, api_key: str, model_name: str, extra: dict) -> dict:
    """Native/litellm vendors: build the model and issue one minimal non-streaming call."""
    from agentscope.message import Msg, TextBlock
    from core.models.chat_models import make_chat_model
    from core.models.providers.registry import get_spec, split_provider_extra

    spec = get_spec(provider)
    start = time.monotonic()
    try:
        model = make_chat_model(
            model=model_name, temperature=0.0, max_tokens=16, timeout=30,
            base_url=base_url, api_key=api_key, provider=provider,
            provider_extra=split_provider_extra(spec, extra or {}), stream=False,
            context_size=int((extra or {}).get("context_length") or 0) or 4096,
            api_protocol=(extra or {}).get("api_protocol"),
        )
        ping_msg = Msg(name="user", content=[TextBlock(type="text", text="hi")], role="user")
        await asyncio.wait_for(model([ping_msg]), timeout=30)
        return {"success": True, "latency_ms": int((time.monotonic() - start) * 1000), "error": None}
    except Exception as exc:
        return {"success": False, "latency_ms": int((time.monotonic() - start) * 1000), "error": str(exc)[:300]}


async def _test_connection(
    provider: str, provider_type: str, base_url: str, api_key: str,
    model_name: str, extra_config: Optional[dict] = None,
) -> dict:
    from core.models.providers.registry import get_spec

    spec, extra = get_spec(provider), extra_config or {}
    if provider_type == "audio":
        from core.chat.audio_transcription import test_audio_connection
        return await test_audio_connection(base_url, api_key, model_name)
    if spec.engine == "openai":
        if spec.id == "azure_openai":
            return await _ping_azure(base_url, api_key, extra)
        return await _ping_openai_compat(provider_type, base_url, api_key, model_name)
    return await _ping_via_model(provider, base_url, api_key, model_name, extra)


def _is_desktop_shell(request: Request) -> bool:
    from features.desktop.capability.service import is_desktop_shell_control
    return is_desktop_shell_control(request.headers.get("authorization", ""), request.headers.get("origin"))


# ── Public capabilities & schema endpoints ────────────────────────────────────


@router.get("/capabilities", summary="主模型能力（公开端点，供前端开关）")
def get_main_capabilities(
    db: Session = Depends(get_db),
    user: Optional[UserContext] = Depends(require_auth(False)),
):
    from core.llm.constants import ATTACHMENT_HANDLE_EST_CHARS
    from core.models.reasoning_effort import reasoning_capabilities
    from core.models.vision import model_supports_vision, resolve_vision_config

    cfg = ModelConfigService.get_instance().resolve("main_agent")
    switch_enabled = bool(user and user_can_switch_model(db, user.user_id))
    main_native_vision = model_supports_vision(cfg)
    vision_cfg = resolve_vision_config()
    return success_response(data={
        "main_agent": {
            **reasoning_capabilities(cfg.extra if cfg else {}),
            "supports_vision": main_native_vision,
            "context_length": int(cfg.context_length) if cfg and cfg.context_length else 0,
            "attachment_preview_chars": ATTACHMENT_HANDLE_EST_CHARS,
        },
        "vision": {
            "can_read_image": vision_cfg is not None,
            "native": main_native_vision,
            "bridge_enabled": vision_cfg is not None and not main_native_vision,
        },
        "user_model_switch": {
            "enabled": switch_enabled,
            "models": list_user_selectable_models(db) if switch_enabled else [],
        },
    })


@router.get("/provider-schemas", summary="列出所有厂商及其字段定义")
async def list_provider_schemas(_: None = Depends(require_system_settings)):
    from core.models.providers.registry import to_frontend_schema
    return success_response(data=to_frontend_schema())


# ── Provider endpoints ────────────────────────────────────────────────────────


@router.get("/providers", summary="列出所有模型供应商")
def list_providers_endpoint(_: None = Depends(require_system_settings), db: Session = Depends(get_db)):
    pm = _pricing_map(db)
    return success_response(data=[_provider_to_dict(p, pm.get(p.model_name)) for p in list_providers(db)])


@router.post("/providers", summary="新增模型供应商")
async def create_provider_endpoint(body: ProviderCreateRequest, _: None = Depends(require_system_settings)):
    from core.models.providers.registry import validate_payload

    if err := validate_payload(body.provider, body.provider_type, body.extra_config):
        raise HTTPException(status_code=400, detail=err)
    normalized_url = _normalize_base_url(body.base_url)
    await _validate_provider_config(
        normalized_url, body.api_key, body.model_name, body.provider_type,
        provider=body.provider, extra_config=body.extra_config,
    )
    await _autofill_endpoint_facts(
        body.provider,
        body.provider_type,
        normalized_url,
        body.api_key,
        body.model_name,
        body.extra_config,
    )
    await autofill_embedding_facts(
        body.provider_type, normalized_url, body.api_key, body.model_name, body.extra_config
    )

    def save(db: Session) -> dict:
        provider = create_provider(
            db, display_name=body.display_name, provider_type=body.provider_type, provider=body.provider,
            base_url=normalized_url, api_key=body.api_key, model_name=body.model_name,
            gateway_group=body.gateway_group, weight=body.weight, priority=body.priority,
            extra_config=body.extra_config, is_active=body.is_active,
        )
        if any(k in body.model_dump(exclude_unset=True) for k in ("input_price", "output_price", "currency")):
            _upsert_pricing(
                db, model_name=provider.model_name, input_price=body.input_price,
                output_price=body.output_price, currency=body.currency, display_name=body.display_name,
            )
        return _provider_to_dict(provider, _get_pricing(db, provider.model_name))

    data = await run_in_session(save)
    _invalidate_model_caches()
    return success_response(data=data)


def _provider_and_roles(db: Session, provider_id: str):
    existing = get_provider(db, provider_id)
    return existing, (provider_is_referenced(db, provider_id) if existing is not None else [])


@router.put("/providers/{provider_id}", summary="更新模型供应商")
async def update_provider_endpoint(
    provider_id: str, body: ProviderUpdateRequest, _: None = Depends(require_system_settings),
):
    from core.models.providers.registry import validate_payload

    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    price_fields = {k: fields.pop(k) for k in ("input_price", "output_price", "currency") if k in fields}

    existing, roles = await run_in_session(_provider_and_roles, provider_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Provider not found")

    new_url = fields.get("base_url", existing.base_url)
    new_key = fields.get("api_key", existing.api_key)
    new_model = fields.get("model_name", existing.model_name)
    new_type = fields.get("provider_type", existing.provider_type)
    new_provider = fields.get("provider", getattr(existing, "provider", "openai_compatible"))
    new_extra = fields.get("extra_config", existing.extra_config or {})
    if new_type != existing.provider_type and any(ROLE_DEFINITIONS.get(r, {}).get("type") != new_type for r in roles):
        raise HTTPException(400, "请先取消该模型的角色分配，再修改模型类型")
    if err := validate_payload(new_provider, new_type, new_extra):
        raise HTTPException(status_code=400, detail=err)

    if any(k in fields for k in ("base_url", "api_key", "model_name", "provider", "extra_config")):
        new_url = _normalize_base_url(new_url)
        await _validate_provider_config(
            new_url, new_key, new_model, new_type, provider=new_provider, extra_config=new_extra,
        )
        fields["base_url"] = new_url

    if "extra_config" in fields:
        from core.models.thinking_off import forget_control

        # The thinking field and the thinking-off control are facts about this endpoint:
        # re-probe only when it changed. The control is observed on the endpoint's wire,
        # so a protocol change invalidates it as well.
        endpoint_changed = (
            _normalize_base_url(new_url) != existing.base_url
            or new_key != existing.api_key
            or new_model != existing.model_name
            or new_provider != getattr(existing, "provider", "openai_compatible")
        )
        if endpoint_changed:
            fields["extra_config"].pop("reasoning_field", None)
        if endpoint_changed or fields["extra_config"].get("api_protocol") != (
            existing.extra_config or {}
        ).get("api_protocol"):
            forget_control(fields["extra_config"])
        await _autofill_endpoint_facts(
            new_provider,
            new_type,
            _normalize_base_url(new_url),
            new_key,
            new_model,
            fields["extra_config"],
        )
    if new_type == "embedding" and any(
        k in fields for k in ("base_url", "model_name", "provider_type", "extra_config")
    ):
        # Facts follow the endpoint/model/target; an unchanged trio keeps them without a probe.
        fields["extra_config"] = dict(fields.get("extra_config", new_extra) or {})
        await autofill_embedding_facts(
            new_type, _normalize_base_url(new_url), new_key, new_model, fields["extra_config"]
        )

    def save(db: Session) -> dict:
        provider = update_provider(db, provider_id, **fields)
        if provider is None:
            raise HTTPException(status_code=404, detail="Provider not found")
        if price_fields:
            _upsert_pricing(db, model_name=provider.model_name, display_name=provider.display_name, **price_fields)
        return _provider_to_dict(provider, _get_pricing(db, provider.model_name))

    data = await run_in_session(save)
    _invalidate_model_caches()
    return success_response(data=data)


@router.delete("/providers/{provider_id}", summary="删除模型供应商")
def delete_provider_endpoint(
    provider_id: str, _: None = Depends(require_system_settings), db: Session = Depends(get_db),
):
    if refs := provider_is_referenced(db, provider_id):
        raise HTTPException(status_code=409, detail=f"该供应商正被以下角色引用，请先取消分配：{', '.join(refs)}")
    if not delete_provider(db, provider_id):
        raise HTTPException(status_code=404, detail="Provider not found")
    _invalidate_model_caches()
    return success_response(data={"deleted": provider_id})


# ── Connectivity testing ──────────────────────────────────────────────────────


@router.post("/providers/{provider_id}/test", summary="测试已保存供应商连通性")
async def test_saved_provider(provider_id: str, _: None = Depends(require_system_settings)):
    provider = await run_in_session(get_provider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    result = await _test_connection(
        getattr(provider, "provider", "openai_compatible"), provider.provider_type,
        _normalize_base_url(provider.base_url), provider.api_key, provider.model_name, provider.extra_config or {},
    )
    await run_in_session(set_provider_test_result, provider_id, result["success"])
    if result["success"] and provider.provider_type == "embedding":
        await settle_saved_embedding_facts(provider_id)
    return success_response(data=result)


@router.post("/providers/test", summary="测试未保存配置连通性（预检）")
async def test_unsaved_provider(body: TestConnectionRequest, _: None = Depends(require_system_settings)):
    result = await _test_connection(
        body.provider, body.provider_type, _normalize_base_url(body.base_url),
        body.api_key, body.model_name, body.extra_config,
    )
    return success_response(data=result)


@router.post("/providers/detect-context", summary="自动探测模型上下文窗口")
async def detect_context_length(body: DetectContextRequest, _: None = Depends(require_system_settings)):
    from core.models.providers.context_probe import discover_context_length

    api_key = body.api_key
    if not api_key and body.provider_id:
        existing = await run_in_session(get_provider, body.provider_id)
        if existing is not None:
            api_key = existing.api_key or ""
    result = await discover_context_length(
        provider=body.provider, base_url=_normalize_base_url(body.base_url),
        api_key=api_key, model_name=body.model_name, allow_error_probe=body.allow_error_probe,
    )
    return success_response(data=result.to_dict())


# ── Role assignment endpoints ─────────────────────────────────────────────────


@router.get("/roles", summary="列出所有角色及当前分配")
def list_roles_endpoint(_: None = Depends(require_system_settings), db: Session = Depends(get_db)):
    return success_response(data=list_role_assignments(db))


@router.put("/roles/{role_key}", summary="为角色分配供应商")
def assign_role_endpoint(
    role_key: str, body: RoleAssignRequest,
    _: None = Depends(require_system_settings), db: Session = Depends(get_db),
):
    if role_key not in ROLE_DEFINITIONS:
        raise HTTPException(status_code=404, detail=f"Unknown role: {role_key}")
    provider = get_provider(db, body.provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    required_type = ROLE_DEFINITIONS[role_key]["type"]
    if provider.provider_type != required_type:
        raise HTTPException(
            status_code=400,
            detail=f"角色 '{role_key}' 需要 {required_type} 类型的供应商，但所选供应商是 {provider.provider_type} 类型",
        )
    required_capability = role_required_capability(role_key)
    if required_capability and not provider_has_capability(provider, required_capability):
        raise HTTPException(
            status_code=400,
            detail=(
                f"「{ROLE_DEFINITIONS[role_key]['label']}」只能指派多模态模型。"
                f"供应商「{provider.display_name}」未声明支持读图——请先编辑该供应商并"
                f"打开「支持读图（多模态）」开关，或改选一个多模态模型。"
            ),
        )
    if not assign_role(db, role_key, body.provider_id):
        raise HTTPException(status_code=400, detail="Assignment failed")
    _invalidate_model_caches()
    return success_response(data={"role_key": role_key, "provider_id": body.provider_id})


@router.delete("/roles/{role_key}", summary="取消角色分配")
def unassign_role_endpoint(role_key: str, _: None = Depends(require_system_settings), db: Session = Depends(get_db)):
    if role_key not in ROLE_DEFINITIONS:
        raise HTTPException(status_code=404, detail=f"Unknown role: {role_key}")
    unassign_role(db, role_key)
    _invalidate_model_caches()
    return success_response(data={"role_key": role_key, "provider_id": None})


# ── Export / Import ───────────────────────────────────────────────────────────


async def _require_model_export_access(
    request: Request,
    authorization: Optional[str] = Header(None),
    user: Optional[UserContext] = Depends(require_auth(False)),
) -> None:
    scope = (os.getenv("DESKTOP_MODEL_SYNC_SCOPE") or "").strip().lower()
    if scope == "authenticated" and user is not None:
        return
    await require_config(request, authorization=authorization)


@router.get("/export", summary="导出模型配置")
def export_endpoint(_: None = Depends(_require_model_export_access), db: Session = Depends(get_db)):
    return success_response(data=export_all(db))


async def _require_import_control(request: Request):
    if _is_desktop_shell(request):
        return
    await require_config(request=request, authorization=request.headers.get("authorization"))


@router.post("/import", summary="导入模型配置")
def import_endpoint(
    body: ImportRequest, request: Request,
    _: None = Depends(_require_import_control), db: Session = Depends(get_db),
):
    from features.desktop.bridge.model_credentials import sanitize_import

    if any(str(p.get("api_key") or "").startswith(("dcap2.", "desktop-capability:")) for p in body.providers):
        if not _is_desktop_shell(request):
            raise HTTPException(status_code=403, detail="desktop shell control required")
    try:
        payload = sanitize_import(body.model_dump())
        result = import_all(db, payload, overwrite=body.overwrite)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if result.get("changed", True):
        _invalidate_model_caches()
    return success_response(data=result)

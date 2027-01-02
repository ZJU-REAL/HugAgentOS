"""Freeze the governed asset versions one run uses.

``bind_runtime_assets`` resolves them before the first model request; every later request only swaps
the evidence of what was sent (``rebind_execution_manifest``). The agent carries the bundle, and the
turn's Episode stores it.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.capabilities.skills.loading import loader_factory
from core.evolution.constants import (
    ASSET_KB,
    ASSET_MEMORY,
    ASSET_MODEL,
    ASSET_ONTOLOGY,
    ASSET_PROMPT,
    ASSET_SKILL,
    ASSET_WORKFLOW,
)
from core.evolution.contract import AssetBundle, AssetRef, build_bundle
from core.evolution.edition import active_ontology_versions
from core.foundation.config.settings import settings
from core.foundation.harness.registry.capability_runtime import get
from core.foundation.harness.registry.core_services import active_prompt_versions
from core.foundation.harness.registry.run_capabilities import has_run_capabilities

logger = logging.getLogger(__name__)


def _safe(resolver, label: str, degraded: List[str]) -> List[AssetRef]:
    try:
        return list(resolver() or [])
    except Exception as exc:
        logger.debug("[binder] %s resolution failed: %s", label, exc)
        degraded.append(label)
        return []


def _prompt_refs() -> List[AssetRef]:
    return [
        AssetRef(
            kind=ASSET_PROMPT,
            asset_id=kind,
            version=str(active.get("id") or "default"),
            detail={"label": active.get("label") or ""},
        )
        for kind, active in active_prompt_versions()
    ]


def _prompt_refs_from_manifest(manifest: Dict[str, Any]) -> List[AssetRef]:
    refs: List[AssetRef] = []
    for section in (manifest.get("prompt_manifest") or {}).get("sections") or []:
        if not isinstance(section, dict):
            continue
        sid, chash = str(section.get("id") or ""), str(section.get("content_hash") or "")
        if sid and chash:
            refs.append(
                AssetRef(
                    kind=ASSET_PROMPT,
                    asset_id=sid,
                    version=str(section.get("version") or chash),
                    detail={
                        "origin": str(section.get("origin") or "unknown"),
                        "content_hash": chash,
                        "trust": str(section.get("trust") or "runtime"),
                    },
                )
            )
    return refs


def _skill_refs(
    skill_ids: Optional[List[str]], run_id: Optional[str] = None, *, capability_scope: str = ""
) -> List[AssetRef]:
    if not skill_ids:
        return []

    try:
        metadata: Dict[str, Any] = loader_factory.get_skill_loader().load_all_metadata() or {}
    except Exception:
        metadata = {}

    bindings: Dict[str, Dict[str, Any]] = {}
    try:
        if (
            has_run_capabilities()
            and run_id
            and (prepared := get(run_id, scope_id=capability_scope)) is not None
        ):
            bindings = {
                name: {
                    **entry,
                    "execution_plane": prepared.execution_plane,
                    "capability_scope": capability_scope,
                }
                for name, entry in prepared.bindings.items()
            }
    except Exception:
        bindings = {}

    refs: List[AssetRef] = []
    for skill_id in skill_ids:
        item = metadata.get(skill_id) or {}
        if isinstance(item, dict):
            version, source = str(item.get("version") or ""), str(item.get("source") or "")
        else:
            version, source = str(getattr(item, "version", "") or ""), str(
                getattr(item, "source", "") or ""
            )
        detail: Dict[str, Any] = {"source": source} if source else {}
        if binding := bindings.get(skill_id):
            detail["binding"] = {k: v for k, v in binding.items() if v is not None}
            if binding.get("revision"):
                version = str(binding["revision"])
        refs.append(
            AssetRef(
                kind=ASSET_SKILL,
                asset_id=skill_id,
                version=version or ("fs" if source == "filesystem" else "unversioned"),
                detail=detail,
            )
        )
    return refs


def _ontology_refs() -> List[AssetRef]:
    return [
        AssetRef(kind=ASSET_ONTOLOGY, asset_id=pack_id, version=version_id)
        for pack_id, version_id in active_ontology_versions()
    ]


def _memory_refs(memory_enabled: bool, workspace_id: str) -> List[AssetRef]:
    effective = bool(memory_enabled and settings.memory.enabled)
    return [
        AssetRef(
            kind=ASSET_MEMORY,
            asset_id=f"policy:{workspace_id or 'default'}",
            version="v2",
            detail={
                "enabled": effective,
                "retrieval_budget_ms": settings.memory.retrieval_budget_ms,
                "layers": {
                    "profile": {"enabled": effective},
                    "fact": {
                        "enabled": effective,
                        "layered": bool(settings.memory.layered_enabled),
                        "dedup_min_score": settings.memory.procedure_dedup_min_score,
                    },
                    "graph": {"enabled": bool(effective and settings.memory.graph_enabled)},
                },
            },
        )
    ]


def _model_refs(model_name: Optional[str], provider_id: Optional[str]) -> List[AssetRef]:
    if not model_name and not provider_id:
        return []
    return [
        AssetRef(
            kind=ASSET_MODEL, asset_id=str(provider_id or "default"), version=str(model_name or "")
        )
    ]


def _kb_refs(kb_ids: Optional[List[str]]) -> List[AssetRef]:
    return [AssetRef(kind=ASSET_KB, asset_id=str(kb_id), version="") for kb_id in (kb_ids or [])]


def _workflow_refs(
    chat_mode: Optional[str],
    policy_version: Optional[str],
    profile_id: Optional[str] = None,
) -> List[AssetRef]:
    return [
        AssetRef(
            kind=ASSET_WORKFLOW,
            asset_id=f"profile:{profile_id or 'builtin'}",
            version=policy_version or "builtin",
            detail={"chat_mode": chat_mode or "default"},
        )
    ]


def _manifest_to_dict(execution_manifest: Any) -> Optional[Dict[str, Any]]:
    if hasattr(execution_manifest, "to_dict"):
        return dict(execution_manifest.to_dict())
    if isinstance(execution_manifest, dict):
        return dict(execution_manifest)
    return None


def bind_runtime_assets(
    *,
    run_id: Optional[str] = None,
    capability_scope: str = "",
    skill_ids: Optional[List[str]] = None,
    kb_ids: Optional[List[str]] = None,
    model_name: Optional[str] = None,
    model_provider_id: Optional[str] = None,
    chat_mode: Optional[str] = None,
    memory_enabled: bool = False,
    workspace_id: str = "default",
    workflow_policy_version: Optional[str] = None,
    orchestration_profile_id: Optional[str] = None,
    execution_manifest: Optional[Any] = None,
    manifest_required: bool = False,
) -> AssetBundle:
    """Resolve and pin everything this run depends on; degrades to partial on resolver errors."""
    degraded: List[str] = []
    refs: List[AssetRef] = []
    try:
        manifest_payload: Dict[str, Any] = (
            _manifest_to_dict(execution_manifest) or {} if execution_manifest is not None else {}
        )
    except Exception as exc:
        logger.debug("[binder] execution manifest conversion failed: %s", exc)
        manifest_payload = {}
        degraded.append("execution_manifest")

    if exact_prompt_refs := _prompt_refs_from_manifest(manifest_payload):
        refs += exact_prompt_refs
    else:
        refs += _safe(_prompt_refs, "prompt", degraded)
        if manifest_required and "execution_manifest" not in degraded:
            degraded.append("execution_manifest")
    refs += _safe(
        lambda: _skill_refs(skill_ids, run_id, capability_scope=capability_scope), "skill", degraded
    )
    refs += _safe(_ontology_refs, "ontology", degraded)
    refs += _safe(lambda: _memory_refs(memory_enabled, workspace_id), "memory", degraded)
    refs += _safe(lambda: _model_refs(model_name, model_provider_id), "model", degraded)
    refs += _safe(lambda: _kb_refs(kb_ids), "kb", degraded)
    refs += _safe(
        lambda: _workflow_refs(chat_mode, workflow_policy_version, orchestration_profile_id),
        "workflow",
        degraded,
    )

    bundle = build_bundle(
        refs,
        partial=bool(degraded),
        captured_at=datetime.now(timezone.utc).isoformat(),
        execution_manifest=manifest_payload,
    )
    if degraded:
        logger.info("[binder] partial bundle %s (degraded: %s)", bundle.bundle_id, degraded)
    return bundle


def rebind_execution_manifest(*, base_bundle: AssetBundle, execution_manifest: Any) -> AssetBundle:
    """Replace request evidence without re-resolving the run's frozen asset versions."""
    if base_bundle is None:
        raise ValueError("base bundle is required for manifest-only rebind")
    manifest_payload = (
        execution_manifest.evidence()
        if callable(getattr(execution_manifest, "evidence", None))
        else _manifest_to_dict(execution_manifest)
    )
    if manifest_payload is None:
        raise TypeError("execution manifest must be serializable")
    return build_bundle(
        list(base_bundle.refs),
        partial=base_bundle.partial,
        captured_at=base_bundle.captured_at,
        execution_manifest=manifest_payload,
    )

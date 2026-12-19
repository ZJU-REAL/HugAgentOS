"""Runtime Binder — freeze the governed asset versions one run uses."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.evolution.constants import (
    ASSET_KB, ASSET_MEMORY, ASSET_MODEL, ASSET_ONTOLOGY, ASSET_PROMPT, ASSET_SKILL, ASSET_WORKFLOW,
)
from core.evolution.contract import AssetBundle, AssetRef, build_bundle

logger = logging.getLogger(__name__)

_MAX_CACHED_BUNDLES = 512
_MAX_CACHED_RUN_BINDINGS = 4096


def _remember(bundle: AssetBundle, run_id: Optional[str], capability_scope: str = "") -> None:
    state = process_state()
    with state.lock:
        state.bundles[bundle.bundle_id] = bundle
        if run_id:
            key = (str(run_id), str(capability_scope))
            state.run_to_bundle.pop(key, None)
            state.run_to_bundle[key] = bundle.bundle_id
        if len(state.bundles) > _MAX_CACHED_BUNDLES:
            evicted = set(list(state.bundles.keys())[: len(state.bundles) - _MAX_CACHED_BUNDLES])
            for stale in evicted:
                state.bundles.pop(stale, None)
            for run_key in [k for k, v in state.run_to_bundle.items() if v in evicted]:
                state.run_to_bundle.pop(run_key, None)
        if (overflow := len(state.run_to_bundle) - _MAX_CACHED_RUN_BINDINGS) > 0:
            for run_key in list(state.run_to_bundle.keys())[:overflow]:
                state.run_to_bundle.pop(run_key, None)


def get_bundle(bundle_id: str) -> Optional[AssetBundle]:
    with process_state().lock:
        return process_state().bundles.get(bundle_id)


def resolve_bundle_for_run(run_id: str, *, capability_scope: str = "") -> Optional[AssetBundle]:
    with process_state().lock:
        bid = process_state().run_to_bundle.get((str(run_id), str(capability_scope)))
        return process_state().bundles.get(bid) if bid else None


def clear_run_binding(run_id: Optional[str], *, capability_scope: str = "") -> None:
    """Clear this run's index entry when final request evidence could not be rebound."""
    if not run_id:
        return
    with process_state().lock:
        process_state().run_to_bundle.pop((str(run_id), str(capability_scope)), None)


def _safe(resolver, label: str, degraded: List[str]) -> List[AssetRef]:
    try:
        return list(resolver() or [])
    except Exception as exc:
        logger.debug("[binder] %s resolution failed: %s", label, exc)
        degraded.append(label)
        return []


def _prompt_refs() -> List[AssetRef]:
    from core.harness.registry.model_services import active_prompt_versions

    return [
        AssetRef(kind=ASSET_PROMPT, asset_id=kind, version=str(active.get("id") or "default"), detail={"label": active.get("label") or ""})
        for kind, active in active_prompt_versions()
    ]


def _prompt_refs_from_manifest(manifest: Dict[str, Any]) -> List[AssetRef]:
    refs: List[AssetRef] = []
    for section in (manifest.get("prompt_manifest") or {}).get("sections") or []:
        if not isinstance(section, dict):
            continue
        sid, chash = str(section.get("id") or ""), str(section.get("content_hash") or "")
        if sid and chash:
            refs.append(AssetRef(
                kind=ASSET_PROMPT, asset_id=sid, version=str(section.get("version") or chash),
                detail={"origin": str(section.get("origin") or "unknown"), "content_hash": chash, "trust": str(section.get("trust") or "runtime")},
            ))
    return refs


def _skill_refs(skill_ids: Optional[List[str]], run_id: Optional[str] = None, *, capability_scope: str = "") -> List[AssetRef]:
    if not skill_ids:
        return []
    from core.capabilities.skills.loader_factory import get_skill_loader

    try:
        metadata: Dict[str, Any] = get_skill_loader().load_all_metadata() or {}
    except Exception:
        metadata = {}

    bindings: Dict[str, Dict[str, Any]] = {}
    try:
        from core.harness.registry.capability_runtime import get as get_prepared_run
        from core.harness.registry.run_capabilities import has_run_capabilities

        if has_run_capabilities() and run_id and (prepared := get_prepared_run(run_id, scope_id=capability_scope)) is not None:
            bindings = {
                name: {**entry, "execution_plane": prepared.execution_plane, "capability_scope": capability_scope}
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
            version, source = str(getattr(item, "version", "") or ""), str(getattr(item, "source", "") or "")
        detail: Dict[str, Any] = {"source": source} if source else {}
        if binding := bindings.get(skill_id):
            detail["binding"] = {k: v for k, v in binding.items() if v is not None}
            if binding.get("revision"):
                version = str(binding["revision"])
        refs.append(AssetRef(
            kind=ASSET_SKILL, asset_id=skill_id,
            version=version or ("fs" if source == "filesystem" else "unversioned"),
            detail=detail,
        ))
    return refs


def _ontology_refs() -> List[AssetRef]:
    from core.db.engine import SessionLocal
    from core.db.models import OntologyPack

    with SessionLocal() as db:
        return [
            AssetRef(kind=ASSET_ONTOLOGY, asset_id=str(pack.pack_id), version=str(active))
            for pack in db.query(OntologyPack).all()
            if (active := getattr(pack, "active_version_id", None))
        ]


def _memory_refs(memory_enabled: bool, workspace_id: str) -> List[AssetRef]:
    from core.config.settings import settings

    effective = bool(memory_enabled and settings.memory.enabled)
    return [AssetRef(
        kind=ASSET_MEMORY, asset_id=f"policy:{workspace_id or 'default'}", version="v2",
        detail={
            "enabled": effective,
            "retrieval_budget_ms": settings.memory.retrieval_budget_ms,
            "layers": {
                "profile": {"enabled": effective},
                "fact": {"enabled": effective, "layered": bool(settings.memory.layered_enabled), "dedup_min_score": settings.memory.procedure_dedup_min_score},
                "graph": {"enabled": bool(effective and settings.memory.graph_enabled)},
            },
        },
    )]


def _model_refs(model_name: Optional[str], provider_id: Optional[str]) -> List[AssetRef]:
    if not model_name and not provider_id:
        return []
    return [AssetRef(kind=ASSET_MODEL, asset_id=str(provider_id or "default"), version=str(model_name or ""))]


def _kb_refs(kb_ids: Optional[List[str]]) -> List[AssetRef]:
    return [AssetRef(kind=ASSET_KB, asset_id=str(kb_id), version="") for kb_id in (kb_ids or [])]


def _workflow_refs(
    chat_mode: Optional[str], policy_version: Optional[str], profile_id: Optional[str] = None,
) -> List[AssetRef]:
    return [AssetRef(
        kind=ASSET_WORKFLOW, asset_id=f"profile:{profile_id or 'builtin'}",
        version=policy_version or "builtin", detail={"chat_mode": chat_mode or "default"},
    )]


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
        manifest_payload: Dict[str, Any] = _manifest_to_dict(execution_manifest) or {} if execution_manifest is not None else {}
    except Exception as exc:
        logger.debug("[binder] execution manifest conversion failed: %s", exc)
        manifest_payload = {}
        degraded.append("execution_manifest")

    if exact_prompt_refs := _prompt_refs_from_manifest(manifest_payload):
        refs += exact_prompt_refs
    else:
        refs += _safe(lambda: _prompt_refs(), "prompt", degraded)
        if manifest_required and "execution_manifest" not in degraded:
            degraded.append("execution_manifest")
    refs += _safe(lambda: _skill_refs(skill_ids, run_id, capability_scope=capability_scope), "skill", degraded)
    refs += _safe(lambda: _memory_refs(memory_enabled, workspace_id), "memory", degraded)
    refs += _safe(lambda: _model_refs(model_name, model_provider_id), "model", degraded)
    refs += _safe(lambda: _kb_refs(kb_ids), "kb", degraded)
    refs += _safe(lambda: _workflow_refs(chat_mode, workflow_policy_version, orchestration_profile_id), "workflow", degraded)

    bundle = build_bundle(
        refs, partial=bool(degraded),
        captured_at=datetime.now(timezone.utc).isoformat(), execution_manifest=manifest_payload,
    )
    if degraded:
        logger.info("[binder] partial bundle %s (degraded: %s)", bundle.bundle_id, degraded)
    _remember(bundle, run_id, capability_scope)
    return bundle


def rebind_execution_manifest(
    *, run_id: Optional[str], capability_scope: str = "", base_bundle: AssetBundle, execution_manifest: Any,
) -> AssetBundle:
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
    bundle = build_bundle(
        list(base_bundle.refs), partial=base_bundle.partial,
        captured_at=base_bundle.captured_at, execution_manifest=manifest_payload,
    )
    superseded = resolve_bundle_for_run(run_id, capability_scope=capability_scope) if run_id else None
    _remember(bundle, run_id, capability_scope)
    if superseded is not None and superseded.bundle_id != bundle.bundle_id:
        _forget_unreferenced(superseded.bundle_id)
    return bundle


def _forget_unreferenced(bundle_id: str) -> None:
    """Drop a run's previous request evidence once no run index points at it.

    Every model request rebinds; keeping each intermediate request bundle would
    fill the cache with evidence nobody can reach any more.
    """
    state = process_state()
    with state.lock:
        if bundle_id not in state.run_to_bundle.values():
            state.bundles.pop(bundle_id, None)


def reset_for_tests() -> None:
    with process_state().lock:
        process_state().bundles.clear()
        process_state().run_to_bundle.clear()


@dataclass
class RuntimeBindingState:
    bundles: Dict[str, AssetBundle] = field(default_factory=dict)
    run_to_bundle: Dict[tuple[str, str], str] = field(default_factory=dict)
    lock: object = field(default_factory=threading.Lock)


_STATE = RuntimeBindingState()


def process_state() -> RuntimeBindingState:
    return _STATE

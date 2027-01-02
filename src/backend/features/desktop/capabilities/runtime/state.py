"""Durable desktop run bindings and per-run skill views in the existing business DB."""

from __future__ import annotations
from features.desktop.capabilities import skill_account
from features.desktop.capabilities import skill_hashes
from features.desktop.capabilities import skills

import copy
import hashlib
import json
import threading
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, Optional

from features.desktop.capabilities import registry, store, view
from features.desktop.run_capabilities.provider import PreparedCapabilityOperations
from core.foundation.harness.capability_errors import CapabilityError, IntegrityFailed, PackageMissing, PermissionDenied, ViewUnavailable
from core.capabilities.constants import BUILTIN_PROFILE, KIND_SKILL, LOCAL_PROFILE
from features.desktop.capabilities.paths import require_root
from core.foundation.db.models import ContentBlock
from features.desktop.constants import CAPABILITY_RUN_PREFIX
from features.desktop.observability.projection import insert_for

_lock = threading.RLock()

def _key(run_id):
    return hashlib.sha256(str(run_id).encode()).hexdigest()

def _snapshot_key(run_id, scope_id=""):
    # Preserve every existing main-run ContentBlock and view key byte-for-byte.
    return (_key(run_id) if not scope_id else _key(json.dumps([str(run_id), str(scope_id)], separators=(",", ":"))))

@dataclass(frozen=True)
class PreparedRun(PreparedCapabilityOperations):
    run_id: str
    user_id: str
    profile: Optional[str]
    execution_plane: str
    bindings: dict[str, dict[str, Any]]
    mcp_bindings: dict[str, dict[str, Any]] = field(default_factory=dict)
    mcp_frozen: bool = False
    authorization_fingerprint: Optional[str] = None
    dependency_report: dict = field(default_factory=dict)
    scope_id: str = ""
    unavailable: dict = field(default_factory=dict)

    @property
    def view_dir(self):
        return (require_root() / ".capabilities" / "views" / _snapshot_key(self.run_id, self.scope_id) / "skills")

    def to_dict(self):
        return {
            "run_id": self.run_id,
            "scope_id": self.scope_id,
            "unavailable": copy.deepcopy(self.unavailable),
            "user_id": self.user_id,
            "profile": self.profile,
            "execution_plane": self.execution_plane,
            "bindings": copy.deepcopy(self.bindings),
            "mcp_bindings": copy.deepcopy(self.mcp_bindings),
            "mcp_frozen": self.mcp_frozen,
            "authorization_fingerprint": self.authorization_fingerprint,
            "dependency_report": copy.deepcopy(self.dependency_report),
        }

_SHARED_PREFIX = "desktop_capability_shared:"
_SHARED_REF = "$shared"
_SHARED_MIN_CHARS = 1024

def share(db, value):
    """Store a large value once under its content hash and return a reference to it.

    Every run pins the complete tool definitions of its connectors and its agent's instructions,
    which rarely differ from one run to the next.
    """
    body = json.dumps(value, sort_keys=True)
    if len(body) < _SHARED_MIN_CHARS:
        return value
    digest = hashlib.sha256(body.encode()).hexdigest()
    db.execute(
        insert_for(db, ContentBlock)
        .values(id=_SHARED_PREFIX + digest, payload={"value": value})
        .on_conflict_do_nothing(index_elements=["id"])
    )
    return {_SHARED_REF: digest}

def unshare(db, values):
    """The stored values behind ``values``, in order; anything that is no reference is kept."""
    wanted = {v[_SHARED_REF] for v in values if isinstance(v, dict) and set(v) == {_SHARED_REF}}
    if not wanted:
        return values
    rows = db.query(ContentBlock).filter(ContentBlock.id.in_([_SHARED_PREFIX + d for d in wanted])).all()
    stored = {row.id[len(_SHARED_PREFIX):]: row.payload["value"] for row in rows}
    if set(stored) != wanted:
        raise IntegrityFailed("prepared run refers to missing content")
    return [
        copy.deepcopy(stored[v[_SHARED_REF]]) if isinstance(v, dict) and set(v) == {_SHARED_REF} else v
        for v in values
    ]

def _stored_payload(db, run: PreparedRun) -> dict:
    payload = run.to_dict()
    for binding in payload["mcp_bindings"].values():
        if binding.get("manifest_tools"):
            binding["manifest_tools"] = share(db, binding["manifest_tools"])
    return payload

def get(run_id: str, scope_id: str = "") -> Optional[PreparedRun]:
    with registry._session() as db:
        row = db.get(ContentBlock, CAPABILITY_RUN_PREFIX + _snapshot_key(run_id, scope_id))
        if row is None:
            return None
        payload = copy.deepcopy(row.payload)
        bindings = [b for b in (payload.get("mcp_bindings") or {}).values() if b.get("manifest_tools")]
        for binding, tools in zip(bindings, unshare(db, [b["manifest_tools"] for b in bindings])):
            binding["manifest_tools"] = tools
        return PreparedRun(**payload)

def _component(binding):
    return store.get(KIND_SKILL, binding["profile"], binding["key"], binding["revision"])

def _validate_skill_binding(name: str, binding: dict, run: PreparedRun) -> None:
    if binding["profile"] != BUILTIN_PROFILE:
        inst = registry.get(binding["install_id"])
        # A skill selected explicitly for this turn was frozen with its switch
        # off; removal and ownership still revoke it.
        switched_off = inst is not None and not inst.enabled and not binding.get("explicit_selection")
        if inst is None or inst.state == "removed" or switched_off:
            raise PermissionDenied("capability is no longer authorized", runtime_name=name)
        owner = inst.payload.get("owner_user_id")
        if owner and str(owner) != run.user_id:
            raise PermissionDenied("capability belongs to another user", runtime_name=name)
    comp = _component(binding)
    for iid in binding.get("dependency_install_ids", []):
        if iid.split(":", 2)[1] == BUILTIN_PROFILE:
            continue
        dependency = registry.get(iid)
        if dependency is None or dependency.state == "removed" or not dependency.enabled:
            raise PermissionDenied("skill dependency is no longer authorized", runtime_name=name)
        owner = dependency.payload.get("owner_user_id")
        if owner and str(owner) != run.user_id:
            raise PermissionDenied("skill dependency belongs to another user", runtime_name=name)
    if comp is None or skill_hashes.skill_dir_hash(comp.path) != binding["content_hash"]:
        raise IntegrityFailed("prepared revision is missing or changed", runtime_name=name)

def validate(
    run: PreparedRun,
    *,
    user_id: Optional[str] = None,
    execution_plane: str = "local",
    only_skill: Optional[str] = None,
) -> None:
    """Verify a prepared run is still authorized and its frozen bytes intact."""
    if user_id is not None and run.user_id != str(user_id):
        raise PermissionDenied("prepared run belongs to another user")
    if run.execution_plane != execution_plane:
        raise PackageMissing(
            "prepared execution plane changed; prepare a new run",
            details={"recovery_action": "switch_execution_plane"},
        )
    if run.profile is not None:
        from features.desktop.bridge.identity import state_fingerprint as _state_fingerprint, ensure_current_authorization, get_state
        if (
            run.profile != skill_account.current_account_profile()
            or run.authorization_fingerprint != _state_fingerprint(get_state())
        ):
            raise PermissionDenied("cloud session changed; prepare a new run")
        if only_skill is None and (
            any(b["profile"] not in (BUILTIN_PROFILE, LOCAL_PROFILE) for b in run.bindings.values())
            or any(
                b["install_id"].split(":", 2)[1] not in (LOCAL_PROFILE, "local-json")
                for b in run.mcp_bindings.values()
            )
            or any(
                node["install_id"].split(":", 2)[1] not in (LOCAL_PROFILE, BUILTIN_PROFILE)
                for node in run.dependency_report.get("nodes", [])
            )
        ):
            ensure_current_authorization()
    # 不带 ``only_skill`` 时到此为止：组件级授权由读取方与执行视图各自把关，
    # 被撤销的单个组件只摘掉自己，不牵连这一轮里无关的工具或纯文本。
    if only_skill is None:
        return
    latest = get(run.run_id, scope_id=run.scope_id) or run
    if only_skill in latest.unavailable:
        raise PackageMissing("skill is unavailable in this view", runtime_name=only_skill)
    binding = run.bindings.get(only_skill)
    if binding is None:
        raise PermissionDenied("capability is no longer authorized", runtime_name=only_skill)
    _validate_skill_binding(only_skill, binding, run)

def rebuild(run: PreparedRun) -> None:
    """把执行视图链到冻结的版本目录上。"""
    run = get(run.run_id, scope_id=run.scope_id) or run
    fingerprint = _view_fingerprint(run)
    unavailable = dict(run.unavailable)
    targets: Dict[str, Path] = {}
    for name, binding in run.bindings.items():
        if name in unavailable:
            continue
        try:
            _validate_skill_binding(name, binding, run)
            component = _component(binding)
            if component is None:
                raise IntegrityFailed("prepared revision is missing or changed", runtime_name=name)
            targets[name] = component.path
        except (CapabilityError, OSError, ValueError) as exc:
            unavailable[name] = getattr(exc, "code", "view_unavailable")
    report = view.build_view(run.view_dir, targets, allowed_roots=[require_root()])
    if report.blocked or report.foreign:
        # 名字被真实目录占用或大小写撞名：沙箱绝不能收到一个来路不明的目录。
        raise ViewUnavailable(
            "prepared view is blocked",
            details={"blocked": report.blocked, "foreign": report.foreign},
        )
    if unavailable != run.unavailable:
        run = save(replace(run, unavailable=unavailable))
    with _view_build_lock:
        key = (run.run_id, run.scope_id)
        _view_built[key] = fingerprint
        _view_built.move_to_end(key)
        while len(_view_built) > _VIEW_BUILT_MAX:
            _view_built.popitem(last=False)

def _bind_cloud_identity(run):
    from features.desktop.bridge.identity import state_fingerprint as _state_fingerprint, ensure_current_authorization, get_state
    if not skill_account.account_authorized_for(run.user_id):
        raise PermissionDenied("cloud capabilities belong to another user")
    profile = skill_account.current_account_profile()
    fingerprint = _state_fingerprint(get_state())
    if not profile:
        raise PermissionDenied("cloud session is unavailable")
    if run.profile is not None and (run.profile != profile or run.authorization_fingerprint != fingerprint):
        raise PermissionDenied("cloud session changed; prepare a new run")
    ensure_current_authorization()
    return replace(run, profile=profile, authorization_fingerprint=fingerprint)

def save(run: PreparedRun) -> PreparedRun:
    """Persist the run snapshot; the business DB row is its durable record."""
    with registry._session() as db:
        key = CAPABILITY_RUN_PREFIX + _snapshot_key(run.run_id, run.scope_id)
        row = db.get(ContentBlock, key)
        payload = _stored_payload(db, run)
        if row is None:
            db.add(ContentBlock(id=key, payload=payload))
        else:
            row.payload = payload
    return run

_view_build_lock = threading.Lock()
# (run_id, scope_id) -> fingerprint of the frozen skill set last materialized.
# The frozen store is content-addressed, so an unchanged fingerprint means the
# junction view on disk is already correct. Publishing, disabling or removing a
# capability moves a generation → new fingerprint → rebuild.
# Bounded LRU: an evicted entry only costs one extra rebuild.
_VIEW_BUILT_MAX = 256
_view_built: "OrderedDict[tuple[str, str], tuple]" = OrderedDict()

def _view_fingerprint(run: PreparedRun) -> tuple:
    return (
        registry.generation(),
        skills.view_generation(),
        tuple(sorted((name, b.get("revision")) for name, b in run.bindings.items())),
    )

def _ensure_view(run: PreparedRun) -> None:
    key = (run.run_id, run.scope_id)
    fingerprint = _view_fingerprint(run)
    with _view_build_lock:
        already = _view_built.get(key) == fingerprint
    if not already or not run.view_dir.exists():
        rebuild(run)

def frozen_loader(run: PreparedRun):
    from core.capabilities.skills.backends import CompositeBackend, FilesystemBackend
    from core.capabilities.skills.loading.loader import MultiSourceSkillLoader
    _ensure_view(run)
    # 视图重建可能刚摘掉某个组件，读取方必须拿到落库后的最新 ``unavailable``。
    run = get(run.run_id, scope_id=run.scope_id) or run
    loader = MultiSourceSkillLoader(CompositeBackend([FilesystemBackend(run.view_dir, "prepared")]))
    loader.capability_run = run
    return loader

def view_for_execution(run_id: str, user_id: str, scope_id: str = "") -> Optional[Path]:
    run = get(run_id, scope_id=scope_id)
    if run is None:
        return None
    validate(run, user_id=user_id)
    _ensure_view(run)
    return run.view_dir

_TOOL_SCOPE_PREFIX = "desktop_capability_tool_scope:"

def record_tool_scope(run: PreparedRun, tool_call_id: str, tool_name: str) -> None:
    """Persist adapter ownership before its Intent; collisions never change scope."""
    if not tool_call_id or not tool_name:
        raise IntegrityFailed("tool capability scope requires a durable tool call identity")
    payload = {
        "run_id": run.run_id,
        "user_id": run.user_id,
        "scope_id": run.scope_id,
        "tool_call_id": tool_call_id,
        "tool_name": tool_name,
    }
    key = _TOOL_SCOPE_PREFIX + _key(json.dumps([run.run_id, tool_call_id], separators=(",", ":")))
    with _lock, registry._session() as db:
        row = db.get(ContentBlock, key)
        if row is not None:
            if row.payload != payload:
                raise IntegrityFailed("tool call identity belongs to a different capability scope")
        else:
            db.add(ContentBlock(id=key, payload=payload))

def require_root_tool_scope(run_id: str, user_id: str, tool_call_id: str, tool_name: str) -> None:
    """The legacy recovery adapter can only reconstruct a proven root tool surface."""
    key = _TOOL_SCOPE_PREFIX + _key(json.dumps([run_id, tool_call_id], separators=(",", ":")))
    with registry._session() as db:
        row = db.get(ContentBlock, key)
        if row is not None:
            expected = {
                "run_id": run_id,
                "user_id": user_id,
                "scope_id": "",
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
            }
            if row.payload != expected:
                raise IntegrityFailed("scoped tool recovery requires its original child executor")
            return
        scopes = db.query(ContentBlock.payload["scope_id"].as_string()).filter(
            ContentBlock.id.startswith(CAPABILITY_RUN_PREFIX, autoescape=True),
            ContentBlock.payload["run_id"].as_string() == run_id,
        )
        if any(scope for (scope,) in scopes):
            raise IntegrityFailed("tool recovery has no proven capability scope")

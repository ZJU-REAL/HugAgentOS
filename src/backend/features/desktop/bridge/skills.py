"""桌面双端：云端技能清单同步 + 按需准备（存储层 / 安装索引 / 运行视图）。

桥激活后，本模块随 MCP manifest 的同一轮询、同一枚 capability token 拉取
云端技能清单（``/v1/desktop/capability/skills/manifest``），把它写成**账号
安装意图**（``device_capability_installations``，profile = 当前云端账号）：

- 清单里尚未就绪的技能在同一轮同步里直接下载准备好——登录完成时账号的技能
  就已经可用，界面上没有任何「待下载 / 在本机准备」的手动步骤；
- 本机已就绪（ready）而云端内容哈希变了的技能自动拉新版本到新的 revision
  目录并切换视图；
- 清单是账号的技能**全集**，云端停用的一并下发：本机照样装好，只是初值为停用。
  装了什么由云端定，开不开由本机定，再同步一次不会翻掉用户在本机的开关；
- 从清单消失的技能撤销运行授权；历史 revision 留给运行记录与恢复。

下载的包先落 staging，解压后按同一哈希算法核对内容，再以 ``os.replace`` 发布
成不可变 revision；视图联接在索引提交后重建。切换账号不删文件——另一个账号
的 profile 目录本就隔离，只重建当前用户的视图。
"""

from __future__ import annotations
from features.desktop.capabilities import skill_account
from features.desktop.capabilities import skill_hashes
from features.desktop.capabilities import skill_views
from features.desktop.capabilities import skills

import copy
import logging
import threading
from typing import Any, Dict, List, Optional

from features.desktop.capabilities import registry, skills, store, manifest_order
from core.harness.capability_errors import CloudUnavailable, PackageMissing
from core.capabilities.identity_rules import KIND_SKILL
from features.desktop.capabilities.paths import capabilities_enabled
from core.capabilities.reference import cloud_ref, profile_id

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_sync_lock = threading.Lock()  # one reconcile at a time
_manifest: Optional[Dict[str, Any]] = None
_error: Optional[str] = None


def _profile(state: Dict[str, Any]) -> str:
    from core.capabilities.manifest_protocol import token_subject

    subject = token_subject(str(state.get("token") or ""))
    if not subject:
        raise CloudUnavailable("capability token carries no subject; cannot map an account profile")
    return profile_id(str(state["cloud_base"]), subject)


def _headers(state: Dict[str, Any]) -> Dict[str, str]:
    from features.desktop.bridge.identity import cloud_headers
    return cloud_headers(state)


def _fetch_manifest(state: Dict[str, Any]) -> Dict[str, Any]:
    from core.capabilities.manifest_protocol import validate_skill_manifest
    from features.desktop.bridge import cloud_http

    ticket = manifest_order.begin(KIND_SKILL, _profile(state))
    with _lock:
        current = copy.deepcopy(_manifest)
    headers = {**_headers(state), "Cache-Control": "no-cache"}
    if current:
        headers["If-None-Match"] = f'"{current["revision"]}"'
    resp = cloud_http.get(
        f"{state['cloud_base']}/api/v1/desktop/capability/skills/manifest",
        headers=headers,
        timeout=10.0,
    )
    if resp.status_code == 304 and current:
        return manifest_order.stamp(current, ticket, not_modified=True)
    resp.raise_for_status()
    body = resp.json()
    return manifest_order.stamp(validate_skill_manifest(body.get("data") if isinstance(body, dict) else None), ticket)


def _reconcile_intent(manifest: Dict[str, Any], state: Dict[str, Any]) -> List[str]:
    """Atomically gate intent/cache publication against newer in-flight requests."""
    global _manifest, _error
    from features.desktop.bridge.identity import account_scope

    if manifest_order.not_modified(manifest):
        # 304: this exact snapshot's intent and cache file are already published
        # (a restored snapshot was applied by the process that saved it). Skip the
        # per-row upserts and the cache write; only retry unfinished preparation.
        with account_scope(state):
            with manifest_order.apply(KIND_SKILL, _profile(state), manifest):
                with _lock:
                    _manifest, _error = manifest, None
        return _unfinished(manifest, state)

    with account_scope(state):
        with manifest_order.apply(KIND_SKILL, _profile(state), manifest):
            updates = _apply_intent(manifest, state)
            with _lock:
                _manifest, _error = manifest, None
        # Inside the account scope: a logout that already cleared the cache is never undone.
        from features.desktop.bridge import manifest_cache

        manifest_cache.save(state, KIND_SKILL, manifest)
    return updates


def _unfinished(manifest: Dict[str, Any], state: Dict[str, Any]) -> List[str]:
    """Installations of an already-applied snapshot that still need preparing (read-only)."""
    wanted = {s["skill_id"] for s in manifest["skills"]}
    return [
        inst.install_id
        for inst in registry.list_installations(kind=KIND_SKILL, profile_id=_profile(state))
        if inst.key in wanted and (not inst.ready or inst.payload.get("update_available"))
    ]


def _apply_intent(manifest: Dict[str, Any], state: Dict[str, Any]) -> List[str]:
    """Write current intent while the account and manifest publication locks are held."""
    profile = _profile(state)
    cloud_base = str(state["cloud_base"])
    wanted = {s["skill_id"]: s for s in manifest["skills"]}
    existing = {
        inst.key: inst
        for inst in registry.list_installations(kind=KIND_SKILL, profile_id=profile, include_removed=True)
    }
    needs_prepare: List[str] = []
    for sid, entry in wanted.items():
        before = existing.get(sid)
        inst = registry.upsert(
            profile_id=profile,
            ref=cloud_ref(cloud_base, KIND_SKILL, sid, scope=entry["scope"]),
            display_name=entry["display_name"],
            description=entry["description"],
            version=entry["version"],
            content_hash=entry["content_hash"],
            source="cloud",
            source_plugin=entry["source_plugin"] or None,
            payload={"scope": entry["scope"], "mcp_server_ids": list(entry["mcp_server_ids"])},
            initial_enabled=bool(entry["enabled"]),
        )
        if not inst.ready:
            needs_prepare.append(inst.install_id)
        elif before is not None and before.content_hash != entry["content_hash"]:
            needs_prepare.append(inst.install_id)
        elif inst.payload.get("update_available"):
            needs_prepare.append(inst.install_id)
    for sid, inst in existing.items():
        # 清单是全集，不在里面就是账号里没有了——停用过的仍在清单内，不会走到这。
        if sid not in wanted and inst.state != "removed":
            registry.mark_removed(inst.install_id)
    return needs_prepare


def sync_blocking(state: Dict[str, Any]) -> None:
    """Fetch the cloud skill manifest and reconcile intent + views (background thread only)."""
    global _manifest, _error
    if not capabilities_enabled():
        with _lock:
            _error = "capability store disabled (HUGAGENT_CAPS_ROOT unset)"
        return
    with _sync_lock:
        try:
            from features.desktop.bridge.identity import account_scope

            manifest = _fetch_manifest(state)
            with account_scope(state):
                with manifest_order.apply(KIND_SKILL, _profile(state), manifest):
                    with _lock:
                        changed = _manifest is None or _manifest["revision"] != manifest["revision"]
                    pending = _reconcile_intent(manifest, state)
        except manifest_order.StaleManifest:
            return
        except Exception as exc:  # noqa: BLE001
            from features.desktop.bridge.identity import state_fingerprint as _state_fingerprint, get_state, note_rejected_credential

            note_rejected_credential(state, exc)
            if _state_fingerprint(get_state()) != _state_fingerprint(state):
                return
            from features.desktop.bridge.cloud_http import describe

            with _lock:
                _error = describe(exc)
            logger.warning("[cloud-skills] sync failed: %s", exc)
            return
        prepared = prepare(state, pending) if pending else []
    if changed and not any(row.get("ok") for row in prepared):
        skills.bump_view_generation()
        skill_views.rebuild_views(None)
        from core.capabilities.skills.cache_refresh import refresh_skill_caches

        refresh_skill_caches()
    if changed or prepared:
        logger.info(
            "[cloud-skills] synced revision=%s skills=%d prepared=%d",
            manifest["revision"][:12],
            len(manifest["skills"]),
            len(prepared),
        )


def _download(state: Dict[str, Any], skill_id: str) -> bytes:
    from features.desktop.bridge import cloud_http

    try:
        resp = cloud_http.get(
            f"{state['cloud_base']}/api/v1/desktop/capability/skills/{skill_id}/bundle",
            headers=_headers(state),
            timeout=60.0,
        )
    except CloudUnavailable as exc:
        raise CloudUnavailable(exc.message, ref=skill_id) from exc
    if resp.status_code == 404:
        raise PackageMissing("cloud no longer offers this skill", ref=skill_id)
    if resp.status_code >= 400:
        raise CloudUnavailable(f"bundle download HTTP {resp.status_code}", ref=skill_id)
    return resp.content


def prepare_one(state: Dict[str, Any], install_id: str) -> Dict[str, Any]:
    """Publish verified bytes for this account; failed updates keep the old revision."""
    from features.desktop.capabilities.preparation import prepare_component

    inst = registry.get(install_id)
    if inst is None or inst.kind != KIND_SKILL:
        raise PackageMissing("unknown skill installation", ref=install_id)
    return prepare_component(
        state, inst,
        download=lambda: _download(state, inst.key),
        content_hash=lambda comp: skill_hashes.skill_dir_hash(comp.path, fresh=True),
    ).to_dict()


def prepare(state: Dict[str, Any], install_ids: List[str]) -> List[Dict[str, Any]]:
    """Prepare several installations; one failure never blocks the others."""
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    import time

    started = time.perf_counter_ns()

    def prepare_item(iid):
        try:
            return {"install_id": iid, "ok": True, "installation": prepare_one(state, iid)}
        except Exception as exc:  # noqa: BLE001
            error = exc.to_dict() if hasattr(exc, "to_dict") else {"code": "prepare_failed", "message": str(exc)}
            logger.warning("[cloud-skills] prepare '%s' failed: %s", iid, exc)
            return {"install_id": iid, "ok": False, "error": error}

    # Publication retains its account/hash gate; independent HTTP waits overlap.
    # Preserve input order so error reporting and source precedence are stable.
    if len(install_ids) > 1:
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="cloud-skills") as pool:
            pending = [pool.submit(copy_context().run, prepare_item, iid) for iid in install_ids]
            results = [future.result() for future in pending]
    else:
        results = [prepare_item(iid) for iid in install_ids]
    logger.info("[cloud-skills] packages prepared count=%d elapsed_ms=%.3f", len(results),
                (time.perf_counter_ns() - started) / 1_000_000)
    if any(r["ok"] for r in results):
        skills.bump_view_generation()
        skill_views.rebuild_views(None)
        from core.capabilities.skills.cache_refresh import refresh_skill_caches

        refresh_skill_caches()
    return results


def apply_to_enabled_skill_ids(skill_ids: List[str]) -> List[str]:
    """Merge this account's ready skills into the run's list; drop suppressed and conflicted names."""
    with _lock:
        manifest = _manifest
    if not manifest:
        return skill_ids
    resolution = skills.resolve_for_user(skill_account.current_local_user_id())
    from features.desktop.capabilities.plugins import enabled_cloud_skill_intents

    plugin_intents = enabled_cloud_skill_intents(skill_account.current_local_user_id())
    hidden = set(resolution.conflicts) | (set(resolution.unusable) - plugin_intents)
    ready = [c.runtime_name for c in resolution.chosen.values() if c.source == "cloud"]
    kept = [sid for sid in skill_ids if sid not in hidden]
    seen = set(kept)
    return kept + [
        sid for sid in sorted(set(ready) | plugin_intents) if sid not in seen and sid not in hidden
    ]


def on_account_switch() -> None:
    """A different cloud account is now bridged: forget the old manifest, keep its files."""
    global _manifest, _error
    with _lock:
        _manifest = None
        _error = None
    skills.bump_view_generation()


def restore_manifest(manifest: Dict[str, Any]) -> None:
    """Mount a cached snapshot whose intent this profile already applied in an earlier process."""
    global _manifest
    with _lock:
        _manifest = manifest


def synced_manifest() -> Optional[Dict[str, Any]]:
    """Read the accepted skill snapshot without reconciling or downloading."""
    import copy

    with _lock:
        return copy.deepcopy(_manifest)


def synced_revision() -> Optional[str]:
    """The accepted snapshot's revision only: no copy, for cheap update checks."""
    with _lock:
        return None if _manifest is None else str(_manifest.get("revision") or "")


def status() -> Dict[str, Any]:
    with _lock:
        manifest = _manifest
        err = _error
    from features.desktop.bridge.identity import get_state

    st = get_state()
    profile = None
    installations: List[Dict[str, Any]] = []
    if st and capabilities_enabled():
        try:
            profile = _profile(st)
            installations = [
                inst.to_dict() for inst in registry.list_installations(kind=KIND_SKILL, profile_id=profile)
            ]
        except CloudUnavailable as exc:
            err = err or str(exc)
    return {
        "revision": str((manifest or {}).get("revision") or ""),
        "profile_id": profile,
        "cloud_skill_count": len((manifest or {}).get("skills") or []),
        "installed_count": sum(1 for i in installations if i["state"] == "ready"),
        "pending_count": sum(1 for i in installations if i["state"] == "pending"),
        "installations": installations,
        "last_error": err,
    }


def reset_for_tests() -> None:  # pragma: no cover - 仅测试用
    global _manifest, _error
    with _lock:
        _manifest = None
        _error = None

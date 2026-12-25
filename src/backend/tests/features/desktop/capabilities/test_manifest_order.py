"""Controlled concurrent responses cannot resurrect revoked cloud intentions."""
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import skill_views

from contextlib import contextmanager
import json
import threading
import httpx
import pytest
from features.desktop.capabilities import registry
from core.capabilities.reference import profile_id, cloud_ref
from features.desktop.bridge import skills as cloud_skills
from features.desktop.bridge import bundles as bundles
from features.desktop.bridge import cloud_http, manifest_cache
from core.capabilities.manifest_protocol import build_skill_manifest, build_entity_manifest
from tests.features.desktop.capabilities._cloud_identity import signed_token


def state(subject):
    return {"cloud_base": "https://concurrency.example/tenant", "token": signed_token(u=subject)}


def switch_account(monkeypatch, subject):
    st = state(subject)
    profile = profile_id(st["cloud_base"], subject)
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: st)
    cloud_skills.on_account_switch()
    bundles.on_account_switch()
    monkeypatch.setattr(skill_views, 'rebuild_views', lambda *_: {})
    monkeypatch.setattr('core.capabilities.skills.cache_refresh.refresh_skill_caches', lambda: None)
    monkeypatch.setattr(bundles, "_prepare", lambda *_: None)
    return st, profile


def manifest(kind, digest):
    if kind == "skill":
        entries = (
            []
            if digest is None
            else [
                {
                    "skill_id": "item",
                    "display_name": "Item",
                    "description": "",
                    "version": digest[0],
                    "scope": "shared",
                    "content_hash": digest,
                    "mcp_server_ids": [],
                    "enabled": True,
                    "source_plugin": "",
                }
            ]
        )
        return build_skill_manifest(entries)
    entry = {
        "name": "Item",
        "description": "",
        "version": (digest or "")[0:1],
        "content_hash": digest,
    }
    if kind == "agent":
        entry.update(agent_id="item", is_enabled=True)
    else:
        entry.update(
            install_id="item@user", slug="item", category="", enabled=True, skills=[], mcp=[]
        )
    return build_entity_manifest(kind, [] if digest is None else [entry])


def fetch(kind, st):
    return cloud_skills._fetch_manifest(st) if kind == "skill" else bundles._fetch(kind, st)


def reconcile(kind, snapshot, st):
    if kind == "skill":
        cloud_skills._reconcile_intent(snapshot, st)
    else:
        bundles._reconcile(kind, snapshot, st, prepare=False)


def intend(st, profile, kind):
    return registry.upsert(
        profile_id=profile,
        ref=cloud_ref(st["cloud_base"], kind, "item", scope="shared"),
        content_hash="a" * 64,
        source="cloud",
    )


@contextmanager
def stalled_old_sync(monkeypatch, st, kind, reply):
    """A background sync whose old response arrives only after the body has run."""
    entered, release = threading.Event(), threading.Event()
    failures = []

    def get(url, **kwargs):
        request = httpx.Request("GET", url)
        if threading.current_thread() is not worker:
            return reply(request)
        entered.set()
        assert release.wait(10), "the newer request did not run independently"
        return httpx.Response(200, request=request, json={"data": manifest(kind, "a" * 64)})

    def background():
        try:
            cloud_skills.sync_blocking(st) if kind == "skill" else bundles.sync_kind(kind, st)
        except BaseException as exc:
            failures.append(exc)

    monkeypatch.setattr(cloud_http, "get", get)
    worker = threading.Thread(target=background)
    worker.start()
    try:
        assert entered.wait(5)
        yield
    finally:
        release.set()
        worker.join(10)
    assert not worker.is_alive() and not failures


@pytest.mark.parametrize("kind", ["skill", "agent", "plugin"])
@pytest.mark.parametrize("replacement", [None, "b" * 64], ids=["revoked", "new_version"])
def test_late_background_manifest_cannot_replace_new_checkpoint(
    index_db, caps_root, monkeypatch, kind, replacement
):
    st, profile = switch_account(monkeypatch, kind + str(replacement))
    updated = manifest(kind, replacement)
    inst = intend(st, profile, kind)

    def check():
        row = registry.get(inst.install_id)
        assert row.state == "removed" if replacement is None else row.content_hash == replacement

    def reply(request):
        return httpx.Response(200, request=request, json={"data": updated})

    with stalled_old_sync(monkeypatch, st, kind, reply):
        with bridge_identity.account_scope(st):
            reconcile(kind, fetch(kind, st), st)
        check()
    check()
    cached = cloud_skills._manifest if kind == "skill" else bundles._manifests[kind]
    assert cached["revision"] == updated["revision"]


@pytest.mark.parametrize("kind", ["skill", "agent", "plugin"])
def test_new_failed_request_still_prevents_older_response_resurrection(
    index_db, caps_root, monkeypatch, kind
):
    st, profile = switch_account(monkeypatch, "failed-" + kind)
    inst = intend(st, profile, kind)
    registry.mark_removed(inst.install_id)
    with stalled_old_sync(monkeypatch, st, kind, lambda request: httpx.Response(502, request=request)):
        with pytest.raises(httpx.HTTPStatusError):
            fetch(kind, st)
    assert registry.get(inst.install_id).state == "removed"


@pytest.mark.parametrize("kind", ["skill", "agent", "plugin"])
def test_304_gets_new_private_ticket_without_changing_manifest_hash(
    index_db, caps_root, monkeypatch, kind
):
    st = state("cached-" + kind)
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: st)
    cloud_skills.on_account_switch()
    bundles.on_account_switch()
    payload = manifest(kind, "a" * 64)
    calls = []

    def get(url, **kwargs):
        calls.append(kwargs)
        return httpx.Response(
            200 if len(calls) == 1 else 304,
            request=httpx.Request("GET", url),
            json={"data": payload},
        )

    monkeypatch.setattr(cloud_http, "get", get)
    first = fetch(kind, st)
    reconcile(kind, first, st)
    second = fetch(kind, st)
    assert second._manifest_ticket.sequence > first._manifest_ticket.sequence
    assert json.loads(json.dumps(second)) == payload
    assert calls[1]["headers"]["If-None-Match"] == '"' + payload["revision"] + '"'

    def forbid(*_args, **_kwargs):
        raise AssertionError("a 304 must not rewrite intent rows or the cache file")

    prepared = []
    with monkeypatch.context() as patch:
        patch.setattr(registry, "upsert", forbid)
        patch.setattr(registry, "mark_removed", forbid)
        patch.setattr(manifest_cache, "save", forbid)
        patch.setattr(bundles, "_prepare", lambda _kind, _state, inst: prepared.append(inst.key))
        if kind == "skill":
            assert len(cloud_skills._reconcile_intent(second, st)) == 1
        else:  # Only the unfinished package is retried.
            assert bundles._reconcile(kind, second, st) == 1 and prepared == ["item"]
    from features.desktop.capabilities.manifest_order import StaleManifest

    with pytest.raises(StaleManifest):
        reconcile(kind, first, st)

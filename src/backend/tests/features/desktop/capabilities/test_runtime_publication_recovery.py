"""Regressions for desktop identity, explicit bindings and immutable runs."""

from __future__ import annotations

import asyncio

import pytest

from core.capabilities.manifest_protocol import skill_content_hash
from core.capabilities.reference import profile_id
from core.foundation.db.models import UserShadow
from core.foundation.harness.capability_errors import IntegrityFailed, PackageMissing
from core.workspace.sandbox.runner import server
from features.desktop.bridge import client as bridge_client, gateway as bridge_gateway, identity as bridge_identity, skills as cloud_skills
from features.desktop.capabilities import (
    connectors,
    registry,
    runtime,
    skill_account,
    skill_candidates,
    skill_hashes,
    skills,
    store,
)
from features.desktop.capabilities.paths import revision_for_hash
from features.desktop.capabilities.resolver import Candidate
from features.desktop.skill_backend import CapabilityStoreBackend
from tests.features.desktop.capabilities._cloud_identity import publish_local_skill
from tests.features.desktop.capabilities.runtime_recovery_support import (
    _intent,
    _shell_id,
    _state_v2,
    _zip,
    durable_index,
    state,
)
from tests.sandbox.runner_client import run_runner


@pytest.mark.asyncio
async def test_concurrent_runs_in_same_chat_cannot_repoint_running_script(
    durable_index, caps_root, tmp_path, monkeypatch, isolated_local_skills
):
    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", str(tmp_path / "workspace"))
    publish_local_skill("example", body="v1", owner=None)
    old = runtime.prepare("concurrent-old", "u", skill_ids=["example"])
    publish_local_skill("example", body="v2", owner=None)
    new = runtime.prepare("concurrent-new", "u", skill_ids=["example"])
    first = asyncio.create_task(
        run_runner(
            server.ProcessRequest(
                script_content=f"sleep 0.2; cat {old.view_dir}/example/SKILL.md",
                script_name="old.sh", language="bash", session_id="same-chat",
                user_id="u", capability_view_key=old.view_dir.parent.name,
            )
        )
    )
    await asyncio.sleep(0.05)
    second = await run_runner(
        server.ProcessRequest(
            script_content=f"cat {new.view_dir}/example/SKILL.md",
            script_name="new.sh", language="bash", session_id="same-chat",
            user_id="u", capability_view_key=new.view_dir.parent.name,
        )
    )
    before = await first
    assert (before.exit_code, before.stdout.strip()) == (0, "v1")
    assert (second.exit_code, second.stdout.strip()) == (0, "v2")


def test_multiple_failed_updates_keep_actual_resolved_hash(index_db, caps_root, monkeypatch):
    st, inst = _intent(monkeypatch)
    monkeypatch.setattr(cloud_skills, "_download", lambda *_: _zip({"SKILL.md": "v1"}))
    cloud_skills.prepare_one(st, inst.install_id)
    _intent(monkeypatch, "v2")
    _, latest = _intent(monkeypatch, "v3")
    assert latest.content_hash == skill_content_hash("v3", {})
    assert latest.payload["resolved_content_hash"] == skill_content_hash("v1", {})


@pytest.mark.parametrize("extra", ["__pycache__/evil.pyc", ".git/hooks/evil", "large.bin"])
def test_full_package_hash_never_skips_hidden_or_executable_bytes(
    index_db, caps_root, monkeypatch, extra
):
    st, inst = _intent(monkeypatch)
    store.write_from_files(
        "skill", inst.profile_id, inst.key, revision_for_hash(inst.content_hash),
        {"SKILL.md": "v1", extra: b"unlisted extra"},
    )
    with pytest.raises(IntegrityFailed):
        cloud_skills.prepare_one(st, inst.install_id)
    assert not registry.get(inst.install_id).ready


def test_full_package_hash_rejects_limit_instead_of_skipping(tmp_path, monkeypatch):
    root = tmp_path / "package"
    root.mkdir()
    (root / "SKILL.md").write_text("v1")
    (root / "extra").write_bytes(b"123456789")
    monkeypatch.setattr(skill_hashes, "ARCHIVE_MAX_MEMBER_BYTES", 8)
    with pytest.raises(IntegrityFailed):
        skill_hashes.skill_dir_hash(root, fresh=True)


def test_expired_cloud_token_keeps_local_copy_identity_until_logout(
    durable_index, caps_root, monkeypatch
):
    with durable_index() as db:
        UserShadow.__table__.create(db.get_bind(), checkfirst=True)
        db.add(UserShadow(user_id="local-a", username="A", user_center_id=_shell_id("center-a")))
        db.commit()
    now = [100.0]
    monkeypatch.setattr(bridge_client.time, "time", lambda: now[0])
    monkeypatch.setattr(bridge_identity, "purge_persisted_state", lambda: None)
    monkeypatch.setattr(bridge_identity, "rebuild_identity_views", lambda: None)
    monkeypatch.setattr(bridge_client, "refresh_manifest_async", lambda **kwargs: None)
    publish_local_skill("copy", body="copy", owner="local-a")
    st = _state_v2("a")
    bridge_client.set_state(st["cloud_base"], st["token"], 1)
    now[0] += 2
    assert bridge_identity.get_state() is None
    assert skill_account.current_account_profile() is None
    assert skill_account.current_local_user_id() == "local-a"
    assert CapabilityStoreBackend(local=True).exists("copy")
    bridge_identity.clear_state()
    assert skill_account.current_local_user_id() is None
    assert not CapabilityStoreBackend(local=True).exists("copy")


def test_name_preferences_are_isolated_between_accounts(index_db, monkeypatch, tmp_path):
    def candidate(iid):
        path = tmp_path / iid.rsplit(":", 1)[-1]
        path.mkdir()
        (path / "SKILL.md").write_text("---\nname: same\ndescription: Test\n---\nBody\n")
        return Candidate(
            install_id=iid, runtime_name="same", kind="skill", profile="local", source="local", path=path
        )

    a, b = candidate("skill:local:a"), candidate("skill:local:b")
    monkeypatch.setattr(skill_candidates, "candidates", lambda uid: [a] if uid == "a" else [b])
    registry.set_preference("skill", "same", a.install_id, chosen_by="a")
    assert skills.resolve_for_user("b").chosen["same"].install_id == b.install_id
    registry.set_preference("skill", "same", b.install_id, chosen_by="b")
    assert skills.resolve_for_user("a").chosen["same"].install_id == a.install_id
    assert registry.preferences("skill") == {}
    assert registry.clear_preference("skill", "same", user_id="b")
    assert registry.preferences("skill", user_id="a") == {"same": a.install_id}
    registry.set_preference("mcp", "search", "mcp:local:a", chosen_by="a")
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: "b")
    cands = connectors.json_candidates({"search": {"enabled": True}})
    assert connectors.resolve_bindings(cands).chosen["search"].install_id == "mcp:local-json:search"


def test_enabled_cloud_connector_without_schema_is_unusable(index_db, monkeypatch):
    st = state("a")
    ctx = {
        "state": st, "profile": profile_id(st["cloud_base"], "a"), "manifest_revision": "r1",
        "servers": [{"server_id": "empty", "component": "empty", "tools": [], "schema_hash": "hash"}],
    }
    empty = connectors.cloud_candidates(ctx["profile"], ctx["servers"], {})[0]
    assert not empty.usable and empty.state == "schema_empty"
    disabled = connectors.cloud_candidates(ctx["profile"], ctx["servers"], {"empty": False})[0]
    assert not disabled.usable and disabled.state == "disabled"
    monkeypatch.setattr(bridge_gateway, "bridge_context", lambda: ctx)
    monkeypatch.setattr(bridge_gateway, "local_server_ids", lambda: set())
    monkeypatch.setattr(bridge_gateway, "mcp_json_local_declarations", lambda: {})
    monkeypatch.setattr(bridge_gateway, "mcp_json_local_configs", lambda: {})
    with pytest.raises(PackageMissing):
        bridge_gateway.cloud_gateway_mcp_configs(["empty"])
    unavailable = {}
    assert bridge_gateway.cloud_gateway_mcp_configs(["empty"], unavailable_out=unavailable) == {}
    assert unavailable == {"empty": PackageMissing.code}

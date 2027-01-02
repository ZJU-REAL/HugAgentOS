"""Kubernetes skill delivery keeps account mounts and native process admission."""

import asyncio
import io
import shutil
import subprocess
import sys
import tarfile
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.workspace.sandbox.protocol import ProcessRequest
from core.workspace.sandbox.providers.opensandbox import skills
from core.workspace.sandbox.providers.opensandbox.instances import creation
from core.workspace.sandbox.errors import SandboxError, SandboxConnectError
from tests.db_support import share_factory


@pytest.fixture
def creator(monkeypatch):
    """A Kubernetes provider whose sandbox creation is captured, with resources configured."""
    monkeypatch.setenv("DEPLOY_PROFILE", "kubernetes")
    sandbox = replace(creation.settings.sandbox, cpu="750m", memory="1536Mi")
    monkeypatch.setattr(creation, "settings", replace(creation.settings, sandbox=sandbox))
    monkeypatch.setattr(creation, "credential_mounts", lambda _: [])
    host = creation.CreationMixin()
    host._make_config = lambda: "native-config"
    host._session_expiry_s = lambda: 600
    host._additional_workspace_mounts = AsyncMock(
        return_value=(["space-mount"], {"mount-revision": "current"})
    )
    host._create_owned_sandbox = AsyncMock(return_value=SimpleNamespace(id="native"))
    host._image = "native-image"
    return host


async def test_kubernetes_creation_preserves_space_mounts_and_resource(creator):
    await creator._create_jupyter_sandbox(user_id="alice")
    args, kwargs = creator._create_owned_sandbox.call_args
    assert args == ("native-image",)
    assert kwargs["volumes"] == ["space-mount"]
    assert kwargs["resource"] == {"cpu": "750m", "memory": "1536Mi"}
    assert kwargs["metadata"]["mount-revision"] == "current"
    # execd v1.0.17 otherwise holds every finished command's stream open.
    assert kwargs["env"]["EXECD_API_GRACE_SHUTDOWN"] == "0s"
    # The layout is prepared through execd before the first command, never by the
    # entrypoint: execd starts first, so a command could overtake it.
    assert kwargs["entrypoint"] == ["sandbox-init", "1000"]
    # Snapshot creation receives the same resources and grants.
    await creator._create_jupyter_sandbox(user_id="alice", from_snapshot_id="snapshot")
    restored = creator._create_owned_sandbox.call_args.kwargs
    assert restored["snapshot_id"] == "snapshot"
    assert (restored["resource"], restored["volumes"]) == (kwargs["resource"], kwargs["volumes"])


@pytest.mark.parametrize(
    "problem,message",
    [("no-cpu", "SANDBOX_CPU and SANDBOX_MEMORY"), ("host-credentials", "host credential")],
)
async def test_kubernetes_creation_refuses_what_it_cannot_honour(
    creator, monkeypatch, problem, message
):
    if problem == "no-cpu":
        sandbox = replace(creation.settings.sandbox, cpu="")
        monkeypatch.setattr(creation, "settings", replace(creation.settings, sandbox=sandbox))
    else:
        mounts = [SimpleNamespace(host=object())]
        monkeypatch.setattr(creation, "credential_mounts", lambda _: mounts)
    with pytest.raises(SandboxConnectError, match=message):
        await creator._create_jupyter_sandbox(user_id="alice")
    creator._create_owned_sandbox.assert_not_awaited()


@pytest.fixture
def shared_state(monkeypatch):
    from core.foundation.infra import ephemeral
    state = ephemeral.LocalEphemeralState()
    monkeypatch.setattr(ephemeral, "get_ephemeral_state", lambda: state)
    return state


ALICE = ProcessRequest(script_content="echo test", script_name="test", user_id="alice")


def _sandbox(write_file=None):
    return SimpleNamespace(id="sbx-1", files=SimpleNamespace(write_file=write_file or AsyncMock()),
        commands=SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(exit_code=0))))


@pytest.fixture
def publication(tmp_path, monkeypatch, shared_state):
    from core.capabilities.skills.store import local as publication
    from core.capabilities.catalog import loader
    view = tmp_path / "alice"
    view.mkdir()
    monkeypatch.setattr(skills, "_database_visible", lambda names, user: set(names))
    monkeypatch.setattr(publication, "publication_lock", nullcontext)
    monkeypatch.setattr(publication, "_synced", {})
    monkeypatch.setattr(publication, "materialize_local", lambda user: view if user == "alice" else tmp_path / "other")
    monkeypatch.setattr(loader, "load_catalog", lambda **kw: {"skills": [{"id": "disabled", "enabled": False}]})
    package = view / "selected"
    package.mkdir()
    (package / "SKILL.md").write_text("selected instructions")
    (package / "run.sh").write_text("#!/bin/sh\necho selected")
    (package / "run.sh").chmod(0o755)
    private = tmp_path / "other" / "secret"
    private.mkdir(parents=True)
    (private / "SKILL.md").write_text("private")
    return view


def test_view_contains_only_current_authorized_enabled_skill_bytes(publication):
    disabled = publication / "disabled"
    disabled.mkdir()
    (disabled / "SKILL.md").write_text("disabled")
    result = skills._view_archive(skills._view_files("alice"))
    with tarfile.open(fileobj=io.BytesIO(result)) as archive:
        assert sorted(archive.getnames()) == ["selected/SKILL.md", "selected/run.sh"]
        assert archive.getmember("selected/run.sh").mode == 0o755
    (publication / "selected" / "run.sh").write_text("new revision")
    assert skills._view_archive(skills._view_files("alice")) != result


def test_skill_symlinks_are_rejected_before_upload(publication):
    (publication / "selected" / "leak").symlink_to(publication.parent / "other/secret/SKILL.md")
    with pytest.raises(ValueError, match="软链接"):
        skills._view_archive(skills._view_files("alice"))


async def test_staging_runs_as_user_and_propagates_failure(publication):
    sandbox = _sandbox()
    await skills.stage_skill_view(sandbox, ALICE)
    sandbox.files.write_file.assert_awaited_once()
    call = sandbox.commands.run.call_args_list[0]
    assert str(call.kwargs["opts"].uid) == "1000"
    assert "python3 -c" in call.args[0]
    sandbox.commands.run.side_effect = [SimpleNamespace(exit_code=1), SimpleNamespace(exit_code=0)]
    (publication / "selected" / "SKILL.md").write_text("changed instructions")
    with pytest.raises(SandboxError, match="synchronize authorized"):
        await skills.stage_skill_view(sandbox, ALICE)
    # A failed transfer is never remembered as installed.
    sandbox.commands.run.side_effect = None
    await skills.stage_skill_view(sandbox, ALICE)
    assert sandbox.files.write_file.await_count == 3


async def test_unchanged_view_is_not_retransferred_but_changes_and_resets_are(publication):
    sandbox = _sandbox()
    await skills.stage_skill_view(sandbox, ALICE)
    await skills.stage_skill_view(sandbox, ALICE)
    assert sandbox.files.write_file.await_count == 1
    assert sandbox.commands.run.await_count == 2  # one sync plus its cleanup
    # Revocation is still evaluated for every command.
    (publication / "selected" / "run.sh").write_text("#!/bin/sh\necho revised")
    await skills.stage_skill_view(sandbox, ALICE)
    assert sandbox.files.write_file.await_count == 2
    # A sandbox reset for another session receives the view again.
    await skills.forget_skill_view(sandbox)
    await skills.stage_skill_view(sandbox, ALICE)
    assert sandbox.files.write_file.await_count == 3


async def test_revocation_applies_when_another_worker_installed_the_newer_view(publication):
    worker_a, worker_b = _sandbox(), _sandbox()  # two processes attached to one sandbox
    await skills.stage_skill_view(worker_a, ALICE)
    extra = publication / "granted"
    extra.mkdir()
    (extra / "SKILL.md").write_text("granted later")
    await skills.stage_skill_view(worker_b, ALICE)
    # Revoke it again; worker A's last view equals the current one, but the
    # sandbox holds worker B's newer view, so A must transfer.
    shutil.rmtree(extra)
    await skills.stage_skill_view(worker_a, ALICE)
    assert worker_a.files.write_file.await_count == 2


async def test_concurrent_staging_is_serialized_per_sandbox(publication):
    active, peak = 0, 0

    async def write_file(path, content):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1

    sandbox = _sandbox(write_file=write_file)
    await asyncio.gather(*(skills.stage_skill_view(sandbox, ALICE) for _ in range(3)))
    assert peak == 1


async def test_command_routes_skills_by_mount_mode(monkeypatch):
    """Mounted deployments only relink the view; Kubernetes ``sync`` copies; API keys get neither."""
    import core.workspace.sandbox.providers.opensandbox.execution as execution
    stage, link = AsyncMock(), AsyncMock()
    monkeypatch.setattr(execution, "stage_skill_view", stage)
    monkeypatch.setattr(execution, "link_skill_view", link)
    monkeypatch.delenv("HUGAGENT_CAPS_ROOT", raising=False)
    from core.workspace.sandbox.spaces import transport
    monkeypatch.setattr(transport, "get_space_transport", lambda: SimpleNamespace(before_use=AsyncMock()))
    host = execution.ExecutionMixin()
    host._persistent_setup = AsyncMock()
    host._sync_inputs_to_sandbox = AsyncMock()
    session = SimpleNamespace(sandbox=object())
    request = ProcessRequest(script_content="echo test", script_name="test", user_id="alice")
    monkeypatch.setenv("DEPLOY_PROFILE", "kubernetes")
    monkeypatch.setenv("HUGAGENT_SPACE_MOUNT_MODE", "sync")
    await host._sync_inputs(session, request)
    stage.assert_awaited_once_with(session.sandbox, request)
    monkeypatch.setenv("HUGAGENT_SPACE_MOUNT_MODE", "csi")
    await host._sync_inputs(session, request)
    link.assert_awaited_once_with(session.sandbox, request)
    request.user_id = "api_ak_123"
    await host._sync_inputs(session, request)
    monkeypatch.delenv("DEPLOY_PROFILE")
    request.user_id = "alice"
    await host._sync_inputs(session, request)
    assert (stage.await_count, link.await_count) == (1, 2)
    assert host._sync_inputs_to_sandbox.await_count == 4


def test_installed_view_follows_the_publication_and_never_a_sandbox_symlink(
    publication, tmp_path, monkeypatch
):
    from core.capabilities.catalog import loader

    root, outside = tmp_path / "sandbox" / "skills", tmp_path / "unrelated"
    (root / "deleted").mkdir(parents=True)
    (root / "deleted" / "private").write_text("removed")
    outside.mkdir()
    (outside / "keep").write_text("keep")
    (root / "stale-link").symlink_to(outside)
    script = skills._SYNC_VIEW.replace("Path('/workspace/skills')", f"Path({str(root)!r})")
    archive = tmp_path / "view.tgz"

    def synchronize():
        archive.write_bytes(skills._view_archive(skills._view_files("alice")))
        subprocess.run([sys.executable, "-c", script, str(archive)], check=True)

    def run_skill():
        return subprocess.check_output(["sh", "selected/run.sh"], cwd=root, text=True).strip()

    synchronize()
    assert [item.name for item in root.iterdir()] == ["selected"]
    assert run_skill() == "selected"
    inode = (root / "selected").stat().st_ino
    synchronize()
    assert (root / "selected").stat().st_ino == inode
    # Relative references see the current revision, not the first copy.
    (publication / "selected" / "run.sh").write_text("#!/bin/sh\necho updated")
    synchronize()
    assert run_skill() == "updated"
    # Even a command with no skill path now synchronizes an empty/revoked view.
    revoked = {"skills": [{"id": "selected", "enabled": False}]}
    monkeypatch.setattr(loader, "load_catalog", lambda **kw: revoked)
    synchronize()
    assert list(root.iterdir()) == []
    assert (outside / "keep").read_text() == "keep"


def test_database_enablement_owner_and_dependency_are_checked_without_cache(db_session, monkeypatch):
    from sqlalchemy.orm import sessionmaker
    from core.foundation.db.models import AdminSkill
    share_factory(monkeypatch, sessionmaker(bind=db_session.get_bind()))
    row = AdminSkill(
        skill_id="view-native-test",
        display_name="view",
        description="test",
        skill_content="test",
        owner_user_id="alice",
    )
    db_session.add(row)
    for enabled, dep_status, user_id, visible in (
        (True, "ready", "alice", True),
        (True, "ready", "bob", False),
        (False, "ready", "alice", False),
        (True, "pending", "alice", False),
    ):
        row.is_enabled, row.dep_status = enabled, dep_status
        db_session.commit()
        expected = {row.skill_id} if visible else set()
        assert skills._database_visible([row.skill_id], user_id) == expected


def test_kubernetes_rejects_desktop_cached_publication_instead_of_reusing_it(monkeypatch):
    from core.foundation.harness.registry import run_capabilities
    monkeypatch.setattr(run_capabilities, "has_run_capabilities", lambda: True)
    with pytest.raises(SandboxError, match="desktop capability publication"):
        skills._view_files("alice")

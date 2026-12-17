"""Skill store: publish on write, read published copies, metadata-only registration."""
from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from core.capabilities.constants import SKILL_OWN_MOUNT, SKILL_SHARED_MOUNT

SKILL = "---\nname: {name}\ndescription: {desc}\n---\nRun {name}"


@pytest.fixture
def store(tmp_path, monkeypatch):
    import core.db.engine as dbe
    from core.db import capability_revision
    from core.files.storage import factory
    from core.files.storage.local import LocalStorageBackend
    from core.capabilities.skills import loader_factory
    from core.capabilities.skills.store import hooks, sources

    monkeypatch.delenv("HUGAGENT_CAPS_ROOT", raising=False)
    monkeypatch.setattr(hooks, "RUNNING", True)
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "objects"))
    monkeypatch.setenv("SANDBOX_SKILLS_DIR", str(tmp_path / "local" / "sandbox_skills"))
    storage = LocalStorageBackend()
    uploads: list[str] = []
    original = storage.upload_bytes

    def counting(content, key):
        uploads.append(key)
        return original(content, key)

    storage.upload_bytes = counting
    monkeypatch.setattr(factory.process_state(), "storage_instance", storage)
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    monkeypatch.setattr(sources, "builtin_root", lambda: builtin)
    sources._BUILTIN_CACHE.clear()
    monkeypatch.setattr(sources, "_DESIRED", {"revision": object(), "entries": {}})
    from core.capabilities.skills.store import read as store_read
    monkeypatch.setattr(store_read, "_locations", {})
    from core.capabilities.skills.store import local as store_local
    monkeypatch.setattr(store_local, "_synced", {})
    store_read._cache.clear()
    monkeypatch.setattr(store_read, "_cached_bytes", 0)
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}", connect_args={"check_same_thread": False})
    dbe.Base.metadata.create_all(engine)
    factory_session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(dbe, "SessionLocal", factory_session)
    monkeypatch.setattr(loader_factory, "global_loader", None)
    capability_revision._expire_observed()
    yield SimpleNamespace(
        session=factory_session, storage=storage, uploads=uploads, root=tmp_path / "objects" / "test" / "skills",
        builtin=builtin, drain=hooks.drain, engine=engine,
    )
    hooks.drain()
    loader_factory.global_loader = None
    engine.dispose()


def add(store, skill_id, *, owner=None, files=None, desc="example", ready="ready", column_desc=None):
    from core.capabilities.skills.store import write

    with store.session() as db:
        write.put(db, skill_id, owner=owner, fields=dict(
            skill_content=SKILL.format(name=skill_id, desc=desc), display_name=skill_id,
            description=column_desc or desc, version="1.0.0", tags=[], allowed_tools=[],
            extra_files=dict(files or {}), dependencies={}, is_enabled=True, dep_status=ready))
        db.commit()
    store.drain()


def published(store, skill_id, owner=None):
    scope = "shared" if owner is None else f"users/{owner}"
    base = store.root / scope / skill_id
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob("*") if p.is_file()} if base.exists() else {}


def marker(store, skill_id):
    path = store.root / ".markers" / f"{skill_id}.json"
    return json.loads(path.read_text()) if path.exists() else None


def test_commit_publishes_exact_tree_with_binary_files(store):
    from core.capabilities.skills.binary_files import BINARY_MARKER

    png = b"\x89PNG\x00\x01"
    add(store, "alpha", files={"scripts/run.py": "print(1)",
                               "assets/logo.png": BINARY_MARKER + base64.b64encode(png).decode()})
    tree = published(store, "alpha")
    assert set(tree) == {"SKILL.md", "scripts/run.py", "assets/logo.png"}
    assert tree["assets/logo.png"] == png
    assert set(marker(store, "alpha")["locations"]) == {"shared"}
    assert store.uploads[-2].endswith("alpha/SKILL.md")  # SKILL.md last, then the marker
    assert store.uploads[-1].endswith(".markers/alpha.json")


def test_update_rewrites_only_changed_files_and_removes_dropped_ones(store):
    from core.capabilities.skills.store import write

    add(store, "alpha", files={"a.txt": "a", "b.txt": "b", "old/c.txt": "c"})
    store.uploads.clear()
    with store.session() as db:
        row = write.get_row(db, "alpha")
        write.set_files(row, write={"b.txt": "B"}, remove=["old/c.txt"])
        db.commit()
    store.drain()
    assert published(store, "alpha") == {"SKILL.md": SKILL.format(name="alpha", desc="example").encode(),
                                         "a.txt": b"a", "b.txt": b"B"}
    assert [k.rsplit("/", 1)[-1] for k in store.uploads] == ["b.txt", "alpha.json"]


def test_private_skill_lives_in_owner_scope_and_moves_with_owner(store):
    from core.capabilities.skills.store import write

    add(store, "mine", owner="alice", files={"secrets.json": "{}"})
    assert published(store, "mine", "alice")
    assert not published(store, "mine")
    with store.session() as db:
        write.get_row(db, "mine").owner_user_id = "bob"
        db.commit()
    store.drain()
    assert not published(store, "mine", "alice")
    assert set(published(store, "mine", "bob")) == {"SKILL.md", "secrets.json"}


def test_delete_and_not_ready_unpublish(store):
    from core.capabilities.skills.store import write

    add(store, "gone", files={"x.txt": "x"})
    add(store, "pending")
    with store.session() as db:
        write.delete(db, [write.get_row(db, "gone")])
        write.get_row(db, "pending").dep_status = "pending"
        db.commit()
    store.drain()
    assert published(store, "gone") == {} and marker(store, "gone") is None
    assert published(store, "pending") == {} and marker(store, "pending") is None


def test_rollback_publishes_nothing(store):
    from core.capabilities.skills.store import write

    with store.session() as db:
        write.put(db, "never", owner=None, fields=dict(skill_content=SKILL.format(name="never", desc="d"),
                  display_name="never", description="d", is_enabled=True))
        db.flush()
        db.rollback()
    store.drain()
    assert marker(store, "never") is None


def test_savepoints_publish_only_with_the_outer_commit(store):
    from core.capabilities.skills.store import write

    with store.session() as db:  # a savepoint commits, the outer transaction rolls back
        nested = db.begin_nested()
        write.put(db, "inner", owner=None, fields=dict(skill_content=SKILL.format(name="inner", desc="d"),
                  display_name="inner", description="d", is_enabled=True))
        nested.commit()
        db.rollback()
    store.drain()
    assert marker(store, "inner") is None
    with store.session() as db:  # a savepoint rolls back, the outer transaction commits
        write.put(db, "outer", owner=None, fields=dict(skill_content=SKILL.format(name="outer", desc="d"),
                  display_name="outer", description="d", is_enabled=True))
        db.flush()
        nested = db.begin_nested()
        write.put(db, "dropped", owner=None, fields=dict(skill_content=SKILL.format(name="dropped", desc="d"),
                  display_name="dropped", description="d", is_enabled=True))
        nested.rollback()
        db.commit()
    store.drain()
    assert marker(store, "outer") is not None and marker(store, "dropped") is None


def test_an_interrupted_first_publish_leaves_no_stray_files(store):
    stray = store.root / "shared" / "alpha" / "leftover.txt"
    stray.parent.mkdir(parents=True)
    stray.write_text("from a publish that died before its marker")
    add(store, "alpha", files={"a.txt": "a"})
    assert set(published(store, "alpha")) == {"SKILL.md", "a.txt"}


def test_an_unsafe_package_is_unpublished(store):
    from core.capabilities.skills.store import write

    add(store, "alpha", files={"a.txt": "a"})
    with store.session() as db:
        write.set_files(write.get_row(db, "alpha"), write={"../escape": "x"})
        db.commit()
    store.drain()
    assert published(store, "alpha") == {} and marker(store, "alpha") is None


def test_builtin_is_published_and_a_shared_row_overrides_it(store):
    from core.capabilities.skills.store import publish, write

    (store.builtin / "tool").mkdir()
    (store.builtin / "tool" / "SKILL.md").write_text(SKILL.format(name="tool", desc="shipped"))
    publish.reconcile()
    assert b"shipped" in published(store, "tool")["SKILL.md"]
    add(store, "tool", desc="override")
    assert b"override" in published(store, "tool")["SKILL.md"]
    with store.session() as db:
        write.delete(db, [write.get_row(db, "tool")])
        db.commit()
    store.drain()
    assert b"shipped" in published(store, "tool")["SKILL.md"]


def test_reconcile_repairs_a_write_that_bypassed_the_session(store):
    from core.capabilities.skills.store import publish

    add(store, "alpha", files={"a.txt": "a"})
    with store.engine.begin() as conn:  # a Core statement: no session hook runs
        conn.execute(text("UPDATE admin_skills SET extra_files = :f, updated_at = '2030-01-01 00:00:00'"),
                     {"f": json.dumps({"a.txt": "A"})})
    assert published(store, "alpha")["a.txt"] == b"a"
    publish.reconcile()
    assert published(store, "alpha")["a.txt"] == b"A"


def test_reads_pick_own_copy_and_hide_other_users_private_skills(store):
    from core.capabilities.skills.store import read

    add(store, "shared-one", files={"f.txt": "shared"})
    add(store, "private-one", owner="alice", files={"f.txt": "alice"})
    assert read.read_file("shared-one", "f.txt", "bob") == b"shared"
    assert read.read_file("private-one", "f.txt", "alice") == b"alice"
    with pytest.raises(FileNotFoundError):
        read.read_file("private-one", "f.txt", "bob")
    assert read.manifest("private-one", "bob") is None
    with pytest.raises(FileNotFoundError):
        read.read_file("shared-one", "missing.txt", "bob")


def test_reads_fall_back_to_the_row_while_publication_is_pending(store, monkeypatch):
    from core.capabilities.skills.store import hooks, read, write

    add(store, "alpha", files={"a.txt": "v1"})
    monkeypatch.setattr(hooks, "submit", lambda ids=None: None)  # publication delayed
    with store.session() as db:
        write.set_files(write.get_row(db, "alpha"), write={"a.txt": "v2"})
        db.commit()
    assert published(store, "alpha")["a.txt"] == b"v1"
    assert read.read_file("alpha", "a.txt") == b"v2"


def test_registration_lists_from_metadata_without_touching_files(store, monkeypatch):
    from core.capabilities.skills.loader import MultiSourceSkillLoader
    from core.capabilities.skills.store import index

    add(store, "alpha", desc="frontmatter text", column_desc="admin label", files={"big.bin": "x" * 1000})
    statements = []
    from sqlalchemy import event

    event.listen(store.engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    reads = []
    monkeypatch.setattr(store.storage, "download_bytes", lambda key: reads.append(key))
    loader = MultiSourceSkillLoader()
    [entry] = index.runtime_loaders(loader, ["alpha", "missing"])
    [skill] = asyncio.run(entry.list_skills())
    assert (skill.name, skill.description, skill.dir) == ("alpha", "frontmatter text", "/workspace/skills/alpha")
    assert reads == []
    assert not any("extra_files" in s for s in statements)


def test_view_text_file_serves_published_files_only_to_entitled_users(store, monkeypatch):
    from agentscope.tool import Toolkit
    from core.capabilities.skills.loader import MultiSourceSkillLoader
    from core.llm.tools.skill_tool import register_sandboxed_view_text_file

    add(store, "alpha", files={"scripts/run.py": "print(1)"})
    add(store, "secret", owner="alice", files={"secrets.json": "{}"})
    from core.capabilities.constants import SKILL_VIEW_ROOT

    def make_view(allowed):
        collected = []
        register_sandboxed_view_text_file(SimpleNamespace(append=collected.append), allowed,
                                          MultiSourceSkillLoader(), set(), user_id="bob")

        async def call(path):
            result = collected[0](file_path=path)
            return await result if asyncio.iscoroutine(result) else result
        return call

    view = make_view([SKILL_VIEW_ROOT])  # an unscoped turn: every skill bob may read
    scoped = make_view([f"{SKILL_VIEW_ROOT}/other"])  # an API/eval turn registered only "other"

    def text_of(chunk):
        return "\n".join(getattr(b, "text", None) or b.get("text", "") for b in chunk.content)

    out = text_of(asyncio.run(view("/workspace/skills/alpha/SKILL.md")))
    assert "Run alpha" in out and "/workspace/skills/alpha/scripts/run.py" in out
    assert "Access denied" in text_of(asyncio.run(view("/workspace/skills/secret/secrets.json")))
    assert "File not found" in text_of(asyncio.run(view("/workspace/skills/alpha/nope.txt")))
    assert "Access denied" in text_of(asyncio.run(scoped("/workspace/skills/alpha/SKILL.md")))


def test_local_folders_follow_published_skills(store):
    from core.capabilities.skills.config import get_sandbox_skills_dir
    from core.capabilities.skills.store import local, write

    add(store, "alpha", files={"a.txt": "a"})
    add(store, "mine", owner="alice", files={"m.txt": "m"})
    view = local.materialize_local("alice")
    assert (view / "alpha" / "a.txt").read_text() == "a"
    assert (view / "mine" / "m.txt").read_text() == "m"
    store.uploads.clear()
    stamp = (get_sandbox_skills_dir() / "alpha" / local.STAMP).stat().st_mtime_ns
    local.materialize_local("alice")
    assert (get_sandbox_skills_dir() / "alpha" / local.STAMP).stat().st_mtime_ns == stamp
    with store.session() as db:
        write.delete(db, [write.get_row(db, "alpha")])
        db.commit()
    store.drain()
    view = local.materialize_local("alice")
    assert not (get_sandbox_skills_dir() / "alpha").exists()
    assert not (view / "alpha").exists()


def test_visible_links_and_mount_grants(store, monkeypatch):
    from core.capabilities.skills.store import sources
    from core.files.spaces import mounts

    add(store, "shared-one")
    add(store, "own", owner="alice")
    add(store, "theirs", owner="bob")
    assert sources.visible_links("alice") == {"shared-one": None, "own": "alice"}
    grants = mounts.skill_grants("alice")
    assert [(g.prefix, g.mount_path, g.writable) for g in grants] == [
        ("test/skills/shared/", SKILL_SHARED_MOUNT, False),
        ("test/skills/users/alice/", SKILL_OWN_MOUNT, False),
    ]
    assert mounts.skill_grants("api_ak_x") == ()
    monkeypatch.setenv("DEPLOY_PROFILE", "kubernetes")
    monkeypatch.setenv("HUGAGENT_SPACE_MOUNT_MODE", "sync")
    assert mounts.skill_grants("alice") == ()


def test_link_script_points_view_at_mounts_and_drops_stale_entries(tmp_path):
    from core.sandbox.providers.opensandbox.skills import _LINK_VIEW

    root = tmp_path / "skills"
    (root / "old-folder").mkdir(parents=True)
    (root / "gone").symlink_to("/nowhere")
    (root / "keep").symlink_to("/workspace/.skills/shared/keep")
    script = _LINK_VIEW.replace("'/workspace/skills'", repr(str(root)))
    want = {"keep": "/workspace/.skills/shared/keep", "mine": "/workspace/.skills/own/mine"}
    subprocess.run([sys.executable, "-c", script, json.dumps(want)], check=True)
    assert {p.name: str(p.readlink()) for p in root.iterdir()} == want


def test_kubernetes_sidecar_accepts_read_only_skill_mounts_only(monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "deploy_kit" / "kubernetes"))
    import space_mounts

    for name, value in {"OPENSANDBOX_SPACE_MOUNT_IMAGE": "img", "HUGAGENT_SPACE_SECRET_NAME": "s",
                        "HUGAGENT_SPACE_ENDPOINT": "http://s3", "HUGAGENT_SPACE_BUCKET": "b",
                        "HUGAGENT_SPACE_PREFIX": "prod"}.items():
        monkeypatch.setenv(name, value)

    def volume(path, prefix, read_only=True):
        return SimpleNamespace(mount_path=path, sub_path=prefix, read_only=read_only, ossfs=SimpleNamespace(
            bucket="b", endpoint="http://s3", access_key_id="server-managed",
            access_key_secret="server-managed", options=None))

    spec = {"containers": [{"volumeMounts": []}]}
    space_mounts.apply_object_volumes(spec, [volume("/workspace/.skills/shared", "prod/skills/shared"),
                                             volume("/workspace/myspace/u1", "prod/spaces/users/u1/files", False)])
    assert {v["name"] for v in spec["volumes"]} >= {"hugagent-skills", "hugagent-myspace"}
    space_mounts.apply_object_volumes({"containers": [{"volumeMounts": []}]},
                                      [volume("/workspace/.skills/own", "prod/skills/users/u1")])
    for bad in (volume("/workspace/.skills/shared", "prod/spaces/users/u1/files"),
                volume("/workspace/.skills/shared", "prod/skills/.markers"),
                volume("/workspace/.skills/own", "prod/skills/shared"),
                volume("/workspace/.skills/other", "prod/skills/shared"),
                volume("/workspace/.skills/own", "prod/skills/users/u1", read_only=False),
                volume("/workspace/myspace/u1", "prod/skills/shared")):
        with pytest.raises(ValueError):
            space_mounts.apply_object_volumes({"containers": [{"volumeMounts": []}]}, [bad])


def test_draft_runs_read_sandbox_paths_through_their_registered_folders(tmp_path):
    from core.llm.tools.skill_tool import register_sandboxed_view_text_file

    folder = tmp_path / "local" / "alpha"
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("registered copy")
    loader = SimpleNamespace(draft_dir=lambda sid: str(tmp_path / "drafts" / sid), capability_run=None)
    collected = []
    register_sandboxed_view_text_file(SimpleNamespace(append=collected.append), [str(folder)], loader, set())

    def read(path):
        result = collected[0](file_path=path)
        result = asyncio.run(result) if asyncio.iscoroutine(result) else result
        return "\n".join(getattr(b, "text", None) or b.get("text", "") for b in result.content)

    assert read("/workspace/skills/alpha/notes.txt") == "registered copy"
    assert "Access denied" in read("/workspace/skills/beta/notes.txt")


def test_unscoped_turn_may_read_any_entitled_skill_even_with_none_registered(store):
    from core.capabilities.skills.loader import MultiSourceSkillLoader
    from core.capabilities.constants import SKILL_VIEW_ROOT
    from core.llm.factory.tools.definitions import ToolAssembly
    from core.llm.factory.tools.skill_registration import skill_registration

    def run(**scope):
        request = SimpleNamespace(enabled_skill_ids=[], disable_tools=False, current_user_id="bob",
                                  project_environment=scope.pop("project", None))
        dirs, _loader, _ids = asyncio.run(skill_registration(
            request, _api_scope=scope.get("api"), _eval_scope=None, _log=SimpleNamespace(info=lambda *a: None),
            _prepared_capabilities=None, loader=MultiSourceSkillLoader(), toolkit=ToolAssembly()))
        return dirs

    assert run() == [SKILL_VIEW_ROOT]
    assert run(api=object()) == []
    assert run(project=object()) == []

"""A desktop project publishes its real build directory without a cloud folder."""
import asyncio
import base64
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.foundation.db.engine import Base
from core.foundation.db.models import ChatSession, Project, UserShadow
from core.workspace.sandbox.processes.completion import CompletionMixin
from core.workspace.sandbox.runner import server
from core.workspace.sandbox.path_rules.paths import session_root
from features.sites.desktop_publish import package_local_site
from features.sites.packaging import safe_extract_tar
from tests.db_support import share_factory
from tests.sandbox.runner_client import run_runner

OWNER = {"x-current-user-id": "owner", "x-chat-id": "chat"}


class RunnerProvider(CompletionMixin):
    """The sandbox provider surface over the real in-process runner."""

    async def start_process(self, request, yield_time_ms=10000):
        return vars(await run_runner(server.ProcessRequest(
            script_content=request.script_content, script_name=request.script_name,
            language=request.language, session_id=request.session_id,
            params=request.params, user_id=request.user_id)))

    async def get_file(self, session, path, user_id=None):
        result = await server.get_file(server.GetFileRequest(session_id=session, path=path))
        return base64.b64decode(result.content_b64)


def package(src_dir, headers=OWNER):
    return asyncio.run(package_local_site({"src_dir": str(src_dir)}, headers))


def pack_index_only(monkeypatch):
    """Pack just the page of whatever directory is published."""
    async def pack(src, *_args, **_kwargs):
        return [("index.html", (Path(src) / "index.html").read_bytes())], None

    monkeypatch.setattr('features.sites.packaging.pack_and_fetch_dir', pack)


def refuse_to_pack(monkeypatch):
    async def pack(*args, **kwargs):
        pytest.fail("must reject before packing")

    monkeypatch.setattr('features.sites.packaging.pack_and_fetch_dir', pack)


def unbind_chat(factory):
    with factory() as db:
        db.get(ChatSession, "chat").project_id = None
        db.commit()


@pytest.fixture
def local_project(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'local.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    share_factory(monkeypatch, factory)
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: True)
    monkeypatch.setenv("SCRIPT_RUNNER_WORKSPACE", str(tmp_path / "workspace"))
    root = tmp_path / "Desktop" / "测试站点"
    root.mkdir(parents=True)
    (root / "index.html").write_text("<h1>desktop build</h1>")
    with factory() as db:
        db.add(UserShadow(user_id="owner", username="owner"))
        db.add(Project(project_id="project", name="Desktop", kind="local",
                       owner_user_id="owner", extra_data={"local": {"path": str(root), "slug": "desktop"}}))
        db.add(ChatSession(chat_id="chat", user_id="owner", project_id="project"))
        db.commit()
    yield root, factory
    engine.dispose()


@pytest.mark.parametrize("src_dir", ["", "."])
def test_local_publish_requires_explicit_directory(local_project, monkeypatch, src_dir):
    refuse_to_pack(monkeypatch)
    with pytest.raises(ValueError, match="src_dir"):
        package(src_dir)


@pytest.mark.parametrize("change,status", [("other-user", 403), ("missing-root", 409),
                                          ("relative-root", 409), ("cloud", 403),
                                          ("deleted-project", 409)])
def test_invalid_project_cannot_publish(local_project, monkeypatch, change, status):
    from fastapi import HTTPException
    from datetime import datetime
    root, factory = local_project
    user = "owner"
    with factory() as db:
        project = db.get(Project, "project")
        if change == "other-user":
            user = "stranger"
        elif change == "missing-root":
            project.extra_data = {"local": {"path": str(root / "gone")}}
        elif change == "relative-root":
            project.extra_data = {"local": {"path": "relative"}}
        elif change == "deleted-project":
            project.deleted_at = datetime.utcnow()
        elif change == "cloud":
            monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)
        db.commit()
    with pytest.raises(HTTPException) as exc:
        package(root, {**OWNER, "x-current-user-id": user})
    assert exc.value.status_code == status


@pytest.mark.parametrize("escape", ["sibling", "symlink"])
def test_publish_rejects_paths_outside_bound_project(local_project, monkeypatch, escape):
    root, _ = local_project
    outside = root.parent / (root.name + "-other")
    outside.mkdir()
    source = outside
    if escape == "symlink":
        source = root / "escape"
        source.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="站点目录必须位于") as caught:
        package(source)
    # 报错要说出项目根在哪：只说「不在范围内」模型就只能一条条猜路径。
    assert str(root) in str(caught.value)


def test_bound_project_archive_uses_real_runner(local_project, tmp_path, monkeypatch):
    root, _ = local_project
    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", str(tmp_path / "workspace"))
    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", RunnerProvider)
    data, _ = package(root)
    assert safe_extract_tar(data) == [("index.html", b"<h1>desktop build</h1>")]
    assert not list((tmp_path / "workspace").rglob(".__site_pack_*"))


@pytest.mark.parametrize("path,allowed", [
    ("C:/Users/Aaron/workspace/site", True),
    (r"C:\Users\Aaron\workspace\site", True),
    ("C:/Users/Aaron/workspace-other/site", False),
    ("C:/Users/Aaron/workspace/..\\outside", False),
    ("D:/Desktop/站点/dist", True),
    ("d:/desktop/站点/DIST", True),
    ("D:/Desktop/站点-other/dist", False),
    ("D:/Desktop/站点/../private", False),
    ("E:/Desktop/站点/dist", False),
])
def test_windows_directory_containment(monkeypatch, path, allowed):
    from core.workspace.sandbox.path_rules.containment import containment_error
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", "C:/Users/Aaron/workspace")
    assert (containment_error(path, additional_roots=("D:/Desktop/站点",)) is None) == allowed


def test_boundary_is_the_session_directory_not_the_workspace_root(local_project, tmp_path, monkeypatch):
    """边界是这个会话的工作目录，工作区根下的别处不放行。"""
    unbind_chat(local_project[1])
    workspace = tmp_path / "workspace"
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", str(workspace))
    session_dir = Path(session_root(str(workspace), "chat"))

    inside = session_dir / "sites" / "demo"
    inside.mkdir(parents=True)
    (inside / "index.html").write_text("<h1>in session</h1>")
    outside = workspace / "sites" / "demo"
    outside.mkdir(parents=True)
    (outside / "index.html").write_text("<h1>workspace root</h1>")

    pack_index_only(monkeypatch)
    data, _ = package(inside)
    assert safe_extract_tar(data) == [("index.html", b"<h1>in session</h1>")]
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    refuse_to_pack(monkeypatch)
    for refused in (outside, elsewhere):
        with pytest.raises(ValueError):
            package(refused)

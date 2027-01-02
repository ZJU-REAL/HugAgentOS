"""Delivery of project and session files references the original file, live and re-checked."""

import asyncio
import base64
import importlib
import io
from contextvars import copy_context
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from api.routes.files import download_file, local_file_location
from api.routes.v1.file_upload import overwrite_file
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.loop import pinned_files as workspace
from core.agent.tools.files.write_tool import register_write
from core.agent.tools.reading.read_artifact_tool import register_read_artifact
from core.agent.tools.sandbox import artifact_tools
from core.agent.tools.sandbox.artifact_tools import register_sandbox_get_artifact
from core.agent.tools.workspace_access import WorkspaceAccess
from core.foundation.config.settings import settings
from core.foundation.db.models import Artifact, Project
from core.workspace.files.artifacts.generated import resolve_artifact_files
from core.workspace.files.artifacts.local_reference import (
    authorized_reference,
    is_local_file_ref,
    overwrite_reference,
)
from core.workspace.files.artifacts.lookup import get_artifact
from core.workspace.files.artifacts.reader import fetch_parsed_text, load_artifact_meta
from core.workspace.files.artifacts.service import persist_artifacts
from core.workspace.sandbox.path_rules import resolution as _paths
from fastapi import BackgroundTasks, HTTPException, UploadFile
from features.desktop.local.grants import add_grant, remove_grant
from openpyxl import Workbook
from tests.llm.conftest import authorized_call, bound_ticket, path_ticket
from tests.llm.local_project_test_support import (  # noqa: F401
    PIN_USER,
    bridge_client,
    bridge_headers,
    local_project,
    payload,
    pin_tool,
    project_service,
)


def _pin(scope, *paths, **kwargs) -> dict:
    session = None if scope else "pin-chat"
    kwargs = kwargs or {"file_paths": [str(path) for path in paths]}
    return payload(asyncio.run(pin_tool(scope, session_id=session)(**kwargs)))


def _pin_id(scope, path) -> str:
    return _pin(scope, path)["pinned"][0]["file_id"]


def _call(register, name, *, scope=None, user_id="pin-user", chat_id="pin-chat", **args) -> dict:
    """One tool body, run under whatever ticket the test holds."""
    tools = ToolAssembly()
    register(tools, WorkspaceAccess(chat_id=chat_id, user_id=user_id, scope=scope))
    return payload(asyncio.run(next(t for t in tools if t.name == name)._func(**args)))


def _export(scope, src_path: str) -> dict:
    return _call(
        register_sandbox_get_artifact, "sandbox_get_artifact", scope=scope, src_path=src_path
    )


def _session_dir(monkeypatch, tmp_path, *, grant_target=None) -> Path:
    monkeypatch.setattr(
        "core.workspace.sandbox.path_rules.paths.WORKSPACE", str(tmp_path / "workspace")
    )
    root = Path(_paths.workspace_directory("pin-chat"))
    root.mkdir(parents=True)
    add_grant(str(grant_target or root))
    return root


@pytest.fixture(params=["project", "session"])
def delivered(request, local_project, monkeypatch, tmp_path):
    """A deliverable file and its scope: bound project, or the chat's own directory (no scope)."""
    source, scope = local_project
    if request.param == "session":
        source, scope = _session_dir(monkeypatch, tmp_path) / "report.txt", None
        source.write_text("original report")
    return source, scope


def test_delivery_is_a_live_reference_with_one_id_per_file(delivered, db_session, tmp_path):
    source, scope = delivered
    first = _pin(scope, source, source)
    assert first["ok"] and first["pinned_count"] == 1
    fid = first["pinned"][0]["file_id"]
    assert get_artifact(fid)["path"] == str(source)
    assert local_file_location(fid, PIN_USER, db_session)["path"] == str(source)

    workspace.init_state()  # the next turn
    source.write_text("second version, longer")
    assert _pin_id(scope, "report.txt") == fid
    again = _pin(scope, source)["pinned"][0]
    assert again["file_id"] == fid and again["already_pinned"]
    assert get_artifact(fid)["size"] == source.stat().st_size
    assert load_artifact_meta(fid, "pin-user")["name"] == "report.txt"
    assert fetch_parsed_text(fid, "pin-user") == "second version, longer"
    assert fetch_parsed_text(fid, "other-user") == ""
    response = download_file(
        fid, BackgroundTasks(), mode="direct", inline=True, user=PIN_USER, db=db_session
    )
    assert response.path == str(source)
    persist_artifacts(db_session, "pin-user", "pin-chat", workspace.get_pinned(), scope=scope)
    assert db_session.query(Artifact).count() == 0
    assert not list((tmp_path / "artifacts").glob("*.txt"))
    with pytest.raises(HTTPException):
        local_file_location(fid, SimpleNamespace(user_id="other-user"), db_session)

    renamed = source.with_name("report-v2.txt")
    source.rename(renamed)
    assert _pin_id(scope, renamed) != fid
    assert get_artifact(fid) is None and authorized_reference(fid, "pin-user") is None
    with pytest.raises(HTTPException):
        local_file_location(fid, PIN_USER, db_session)


def test_canvas_saves_into_the_original_for_its_owner_only(delivered, db_session):
    source, scope = delivered
    fid = _pin_id(scope, source)

    def save(content, user):
        upload = UploadFile(filename="report.txt", file=io.BytesIO(content))
        return overwrite_file(fid, upload, SimpleNamespace(user_id=user), db_session)

    assert save(b"saved from Canvas", "pin-user")["file_id"] == fid
    with pytest.raises(HTTPException):
        save(b"unauthorized", "other-user")
    assert source.read_text() == "saved from Canvas" == fetch_parsed_text(fid, "pin-user")


def test_write_and_pin_deliver_the_same_original(delivered, monkeypatch, tmp_path):
    source, scope = delivered
    target = source.with_name("new-report.txt")
    monkeypatch.setattr(
        "core.workspace.sandbox.get_sandbox_provider", lambda: SimpleNamespace(name="script_runner")
    )
    with bound_ticket(path_ticket("Write", target, "write")):
        written = _call(
            register_write,
            "Write",
            scope=scope,
            file_path=str(target),
            content="created",
            register_as_artifact=True,
        )
    assert written["ok"], written
    assert get_artifact(written["file_id"])["path"] == str(target)
    assert target.read_text() == "created"
    pinned = _pin(scope, target)["pinned"][0]
    assert pinned["file_id"] == written["file_id"] and pinned["already_pinned"]
    assert not list((tmp_path / "artifacts").glob("*.txt"))


def test_exports_reference_the_original(local_project, monkeypatch, tmp_path):
    source, scope = local_project
    exported = _export(scope, str(source))
    assert get_artifact(exported["file_id"])["path"] == str(source)
    assert _pin(scope, file_ids=[exported["file_id"]])["pinned_count"] == 1

    scratch = _session_dir(monkeypatch, tmp_path) / "scratch.txt"
    scratch.write_text("scratch output")
    alias, resolve = "/workspace/scratch/output.txt", _paths.to_physical_path
    monkeypatch.setattr(
        artifact_tools,
        "to_physical_path",
        lambda path, user, **kw: str(scratch) if path == alias else resolve(path, user, **kw),
    )
    with bound_ticket(path_ticket("sandbox_get_artifact", scratch, "read")):
        fid = _export(scope, alias)["file_id"]
    assert is_local_file_ref(fid) and get_artifact(fid)["path"] == str(scratch)
    assert not list((tmp_path / "artifacts").glob("*.txt"))


@pytest.mark.parametrize("change", ["deleted", "rebound", "symlink"])
def test_reference_revalidates_project_and_file(local_project, db_session, tmp_path, change):
    source, scope = local_project
    fid = _pin_id(scope, source)
    project = db_session.query(Project).filter_by(project_id=scope.project_id).one()
    outside = tmp_path / "other-project"
    outside.mkdir()
    (outside / "report.txt").write_text("private outside file")
    if change == "deleted":
        project.deleted_at = datetime.now(timezone.utc)
    elif change == "rebound":
        project.extra_data = {"local": {"path": str(outside)}}
    else:
        source.unlink()
        source.symlink_to(outside / "report.txt")
    db_session.commit()
    with pytest.raises(HTTPException):
        local_file_location(fid, PIN_USER, db_session)
    with pytest.raises(PermissionError):
        _pin(scope, outside / "report.txt")


def test_session_reference_does_not_follow_a_new_symlink(
    local_project, db_session, monkeypatch, tmp_path
):
    source = _session_dir(monkeypatch, tmp_path) / "report.txt"
    source.write_text("mine")
    fid = _pin_id(None, source)
    private = tmp_path / "private.txt"
    private.write_text("private data")
    source.unlink()
    source.symlink_to(private)
    with bound_ticket(None), pytest.raises(HTTPException):
        local_file_location(fid, PIN_USER, db_session)


def test_revoked_grant_blocks_pin_and_existing_reference(delivered, db_session, monkeypatch):
    source, scope = delivered
    fid = _pin_id(scope, source)
    # A non-default workspace root is itself granted, which would mask the revoked grant.
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", "/workspace")
    remove_grant(str(source.parent))
    with bound_ticket(None):
        with pytest.raises(PermissionError):
            _pin(scope, source)
        assert fetch_parsed_text(fid, "pin-user") == ""
        with pytest.raises(HTTPException):
            local_file_location(fid, PIN_USER, db_session)


def test_expired_inherited_ticket_cannot_read_or_overwrite_reference(local_project, db_session):
    source, scope = local_project
    fid = _pin_id(scope, source)
    with bound_ticket(path_ticket("Write", source, "write")) as ticket:
        inherited = copy_context()
    remove_grant(str(source.parent))
    # An in-flight approval is valid only until the dispatch completes.
    assert inherited.run(authorized_reference, fid, "pin-user") is not None
    ticket.lifetime.expire()
    assert inherited.run(authorized_reference, fid, "pin-user") is None
    with pytest.raises(HTTPException):
        inherited.run(overwrite_reference, fid, "pin-user", b"unauthorized", db_session)
    assert source.read_text() == "original report"


def test_live_spreadsheet_sheet_read_and_artifact_input(local_project):
    source, scope = local_project
    sheet = source.with_suffix(".xlsx")
    book = Workbook()
    book.active.title = "预算"
    book.active.append(["费用", 125])
    book.save(sheet)
    fid = _pin_id(scope, sheet)
    tools = ToolAssembly()
    register_read_artifact(tools, user_id="pin-user")
    read = next(t for t in tools if t.name == "read_artifact")._func
    response = payload(asyncio.run(read(file_id=fid, sheet_name="预算")))
    assert response["sheet_names"] == ["预算"] and "125" in response["content"]
    content, error = resolve_artifact_files({"input.xlsx": fid}, "pin-user")
    assert error is None and base64.b64decode(content["input.xlsx"]) == sheet.read_bytes()


@pytest.mark.parametrize("logical_alias", [False, True])
def test_export_rejects_project_symlink_escape(local_project, tmp_path, monkeypatch, logical_alias):
    source, scope = local_project
    outside = tmp_path / "outside.txt"
    outside.write_text("outside project")
    source.unlink()
    source.symlink_to(outside)
    path = str(source)
    if logical_alias:
        path, resolve = "/workspace/local/reports/report.txt", _paths.to_physical_path
        monkeypatch.setattr(
            _paths,
            "to_physical_path",
            lambda value, user, **kw: str(outside) if value == path else resolve(value, user, **kw),
        )
    result = _export(scope, path)
    assert "error" in result and "file_id" not in result


@pytest.mark.parametrize(
    "case", ["missing", "directory", "other-session", "symlink", "too-large", "cloud"]
)
def test_path_delivery_rejects_invalid_sources(local_project, monkeypatch, tmp_path, case):
    root = _session_dir(monkeypatch, tmp_path, grant_target=tmp_path)
    source = root / "output.txt"
    if case == "directory":
        source.mkdir()
    elif case in ("other-session", "symlink"):
        other = Path(_paths.workspace_directory("other-chat"))
        other.mkdir(parents=True)
        target = other / "private.txt"
        target.write_text("other conversation")
        if case == "symlink":
            source.symlink_to(target)
        else:
            source = target
    elif case == "too-large":
        source.write_text("oversized")
        small = replace(settings, sandbox=replace(settings.sandbox, artifact_max_bytes=3))
        monkeypatch.setattr(
            importlib.import_module("core.foundation.config.settings"), "settings", small
        )
    elif case == "cloud":
        source.write_text("cloud")
        monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)
    result = _pin(None, source)
    assert result["ok"] is False and result["pinned"] == [] and len(result["failed"]) == 1
    assert workspace.get_pinned() == []


def test_relative_delivery_reports_partial_failure(local_project, monkeypatch, tmp_path):
    (_session_dir(monkeypatch, tmp_path) / "output.txt").write_text("delivered")
    result = _pin(None, "output.txt", "missing.txt")
    assert result["ok"] is True and len(result["pinned"]) == 1 and len(result["failed"]) == 1


def test_design_picker_accepts_local_images_without_pinning(local_project, monkeypatch, tmp_path):
    from core.agent.interaction import confirmation
    from features.sites.tools.design_picker import register_choose_design
    from PIL import Image

    root = _session_dir(monkeypatch, tmp_path)
    options = []
    for name in ("red", "blue"):
        source = root / (name + ".png")
        Image.new("RGB", (2, 2), name).save(source)
        options.append({"id": name, "title": name, "image_path": str(source)})

    async def choose(**kwargs):
        for option in kwargs["options"]:
            assert get_artifact(option["image_file_id"])["mime_type"] == "image/png"
        return {"status": "chosen", "option_id": "blue"}

    monkeypatch.setattr(confirmation, "pick", choose)
    tools = ToolAssembly()
    register_choose_design(tools, chat_id="pin-chat", user_id="pin-user")
    call = authorized_call(
        project_service(tools), tools, "choose_design", question="Select", options=options
    )
    result = payload(asyncio.run(call))
    assert result["ok"] and result["selected_id"] == "blue"
    assert workspace.get_pinned() == []


def test_desktop_bridge_previews_pinned_html_through_http(local_project, db_session, monkeypatch):
    source, scope = local_project
    client, headers = bridge_client(db_session, monkeypatch)
    html = source.with_suffix(".html")
    html.write_text("<!doctype html><meta charset='utf-8'><h1>本机预览</h1>", encoding="utf-8")
    fid = _pin_id(scope, html)

    def preview(**changed):
        return client.get(f"/files/{fid}?inline=1", headers={**headers, **changed})

    with client:
        assert client.get(f"/files/{fid}/local-path", headers=headers).status_code == 200
        response = preview()
        assert response.status_code == 200 and "本机预览" in response.text
        assert response.headers["content-type"].startswith("text/html")
        assert preview(Cookie="jx_session=expired-cloud-cookie").status_code == 200
        assert client.get(f"/files/{fid}?inline=1").status_code == 401
        assert preview(**{"x-desktop-bridge": "wrong"}).status_code == 401
        assert preview(**bridge_headers("another-cloud-user")).status_code == 403
        monkeypatch.delenv("HUGAGENT_DESKTOP_BRIDGE_SECRET")
        assert preview().status_code == 401

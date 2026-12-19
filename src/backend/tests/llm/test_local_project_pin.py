"""Local project delivery uses the original file through the public tools/API."""
import asyncio
import base64
import importlib
import io
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from api.routes import files
from api.routes.files import download_file, local_file_location
from api.routes.v1.file_upload import overwrite_file
from core.config.settings import settings
from core.db.models import Artifact, Project, UserShadow
from core.files.artifacts.generated import resolve_artifact_files as _resolve_artifact_files
from core.files.artifacts.local_reference import is_local_file_ref
from core.files.artifacts.reader import fetch_parsed_text, load_artifact_meta
from core.files.artifacts.service import persist_artifacts
from core.files.artifacts.store import get_artifact
from core.llm.factory.tools.definitions import ToolAssembly
from core.llm.runtime import workspace
from core.llm.tools.read_artifact_tool import register_read_artifact
from core.llm.tools.sandbox_tool import register_sandbox_get_artifact
from core.llm.tools.write_tool import register_write
from core.sandbox.permissions.dispatch_models import (
    CURRENT_PERMISSION_TICKET,
    PermissionIntent,
    PermissionTicket,
)
from core.sandbox.workspace import resolution as _paths
from fastapi import BackgroundTasks, HTTPException, UploadFile
from fastapi.testclient import TestClient
from features.desktop.local.grants import add_grant, remove_grant
from openpyxl import Workbook
from tests.http_support import make_api_app
from tests.llm.conftest import tool_payload
from tests.llm.local_project_test_support import local_project, pin_tool  # noqa: F401


class _CopyProvider:
    async def get_file_to_path(self, session, src, dst, **kwargs):
        data = Path(src).read_bytes()
        Path(dst).write_bytes(data)
        return len(data)


def _pin(scope, *, session_id=None, **kwargs) -> dict:
    return tool_payload(asyncio.run(pin_tool(scope, session_id=session_id)(**kwargs)))


def _pin_id(scope, path) -> str:
    return _pin(scope, file_paths=[str(path)])["pinned"][0]["file_id"]


def _export(scope, src_path: str) -> dict:
    collector = ToolAssembly()
    register_sandbox_get_artifact(collector, chat_id="pin-chat", user_id="pin-user", scope=scope)
    fn = next(t for t in collector if t.name == "sandbox_get_artifact")._func
    return tool_payload(asyncio.run(fn(src_path=src_path)))


def _session_dir(monkeypatch, tmp_path, *, grant_target=None) -> Path:
    monkeypatch.setattr("core.sandbox.workspace.paths.WORKSPACE", str(tmp_path / "workspace"))
    root = Path(_paths.workspace_directory("pin-chat"))
    root.mkdir(parents=True)
    add_grant(str(root if grant_target is None else grant_target))
    return root


def _bridge_headers(user_center_id: str, username: str, *, secret: str = "fixture-only-bridge") -> dict[str, str]:
    encoded = base64.b64encode(json.dumps({"user_center_id": user_center_id, "username": username}).encode()).decode()
    return {"x-desktop-bridge": secret, "x-desktop-bridge-user": encoded}


def test_pin_local_path_opens_original_and_deduplicates(local_project, db_session, tmp_path):
    source, scope = local_project
    result = _pin(scope, file_paths=[str(source)])
    assert result["ok"] and len(result["pinned"]) == 1
    fid = result["pinned"][0]["file_id"]
    again = _pin(scope, file_paths=["report.txt"])
    assert again["pinned"][0]["file_id"] == fid and again["pinned"][0]["already_pinned"]

    user = SimpleNamespace(user_id="pin-user")
    assert local_file_location(fid, user, db_session)["path"] == str(source)
    source.write_text("updated report")
    response = download_file(fid, BackgroundTasks(), mode="direct", inline=True, user=user, db=db_session)
    assert Path(response.path).read_text() == "updated report"

    persist_artifacts(db_session, "pin-user", None, workspace.get_pinned(), scope=scope)
    assert db_session.query(Artifact).count() == 0 and not list((tmp_path / "artifacts").glob("*.txt"))
    with pytest.raises(HTTPException):
        local_file_location(fid, SimpleNamespace(user_id="other-user"), db_session)
    source.unlink()
    with pytest.raises(HTTPException):
        local_file_location(fid, user, db_session)


def test_existing_export_then_pin_does_not_copy_project_file(local_project, db_session, monkeypatch, tmp_path):
    source, scope = local_project
    monkeypatch.setattr("core.sandbox.get_sandbox_provider", lambda: _CopyProvider())
    result = _export(scope, str(source))
    assert result.get("ok"), result
    assert get_artifact(result["file_id"])["path"] == str(source)
    pinned = _pin(scope, file_ids=[result["file_id"]])
    assert pinned["pinned_count"] == 1 and not list((tmp_path / "artifacts").glob("*.txt"))


def test_pinned_file_remains_readable_across_turns_and_saves_to_project(local_project, db_session, monkeypatch, tmp_path):
    source, scope = local_project
    fid = _pin_id(scope, source)
    workspace.init_state()
    assert load_artifact_meta(fid, "pin-user")["name"] == "report.txt"
    assert fetch_parsed_text(fid, "pin-user") == "original report"
    monkeypatch.setenv("HUGAGENT_HOME", str(tmp_path / "home"))
    result = overwrite_file(
        fid, UploadFile(filename="report.txt", file=io.BytesIO(b"saved from Canvas")), SimpleNamespace(user_id="pin-user"), db_session
    )
    assert result["file_id"] == fid and source.read_text() == "saved from Canvas"
    assert fetch_parsed_text(fid, "pin-user") == "saved from Canvas" and fetch_parsed_text(fid, "other-user") == ""
    assert db_session.query(Artifact).count() == 0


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
        local_file_location(fid, SimpleNamespace(user_id="pin-user"), db_session)
    with pytest.raises(PermissionError):
        _pin(scope, file_paths=[str(outside / "report.txt")])


def test_revoked_folder_grant_blocks_pin_and_existing_reference(local_project, db_session):
    source, scope = local_project
    fid = _pin_id(scope, source)
    remove_grant(str(source.parent))
    token = CURRENT_PERMISSION_TICKET.set(None)
    try:
        with pytest.raises(PermissionError):
            _pin(scope, file_paths=["report.txt"])
        assert fetch_parsed_text(fid, "pin-user") == ""
        with pytest.raises(HTTPException):
            local_file_location(fid, SimpleNamespace(user_id="pin-user"), db_session)
    finally:
        CURRENT_PERMISSION_TICKET.reset(token)


def test_live_spreadsheet_sheet_read_and_artifact_input(local_project):
    source, scope = local_project
    sheet = source.with_suffix(".xlsx")
    book = Workbook()
    book.active.title = "预算"
    book.active.append(["费用", 125])
    book.save(sheet)
    fid = _pin_id(scope, sheet)
    collector = ToolAssembly()
    register_read_artifact(collector, user_id="pin-user")
    fn = next(t for t in collector if t.name == "read_artifact")._func
    response = tool_payload(asyncio.run(fn(file_id=fid, sheet_name="预算")))
    assert response["sheet_names"] == ["预算"] and "125" in response["content"]
    content, error = _resolve_artifact_files({"input.xlsx": fid}, "pin-user")
    assert error is None and base64.b64decode(content["input.xlsx"]) == sheet.read_bytes()


def test_scratch_export_references_original(local_project, monkeypatch, tmp_path):
    _, scope = local_project
    root = _session_dir(monkeypatch, tmp_path)
    scratch = root / "scratch.txt"
    scratch.write_text("scratch output")
    ticket_token = CURRENT_PERMISSION_TICKET.set(
        PermissionTicket("sandbox_get_artifact", "export", "", "test-export", (PermissionIntent("local_path", "read", str(scratch), "export original"),))
    )
    original_resolve = _paths.to_physical_path
    monkeypatch.setattr(
        _paths, "to_physical_path",
        lambda path, user, **kwargs: str(scratch) if path == "/workspace/scratch/output.txt" else original_resolve(path, user, **kwargs),
    )
    monkeypatch.setattr("core.sandbox.get_sandbox_provider", lambda: _CopyProvider())
    try:
        result = _export(scope, "/workspace/scratch/output.txt")
    finally:
        CURRENT_PERMISSION_TICKET.reset(ticket_token)
    assert result.get("ok"), result
    assert is_local_file_ref(result["file_id"])
    assert get_artifact(result["file_id"])["path"] == str(scratch) and scratch.read_text() == "scratch output"


def test_write_delivers_original_project_file(local_project, monkeypatch):
    source, scope = local_project
    target = source.parent / "new-report.txt"
    monkeypatch.setattr("core.sandbox.get_sandbox_provider", lambda: SimpleNamespace(name="script_runner"))
    collector = ToolAssembly()
    register_write(collector, chat_id="pin-chat", user_id="pin-user", scope=scope)
    token = CURRENT_PERMISSION_TICKET.set(
        PermissionTicket("Write", "write-call", "", "test-write", (PermissionIntent("local_path", "write", str(target), "create report"),))
    )
    try:
        fn = next(t for t in collector if t.name == "Write")._func
        response = tool_payload(asyncio.run(fn(file_path=str(target), content="created in project", register_as_artifact=True)))
        assert response.get("ok"), response
        pinned = workspace.get_pinned()
        assert len(pinned) == 1 and get_artifact(pinned[0]["file_id"])["path"] == str(target)
        assert target.read_text() == "created in project"
    finally:
        CURRENT_PERMISSION_TICKET.reset(token)


@pytest.mark.parametrize("logical_alias", [False, True])
def test_export_rejects_project_symlink_escape(local_project, tmp_path, monkeypatch, logical_alias):
    source, scope = local_project
    outside = tmp_path / "outside.txt"
    outside.write_text("outside project")
    source.unlink()
    source.symlink_to(outside)
    path = str(source)
    if logical_alias:
        path = "/workspace/local/reports/report.txt"
        original_resolve = _paths.to_physical_path
        monkeypatch.setattr(
            _paths, "to_physical_path",
            lambda value, user, **kwargs: str(outside) if value == path else original_resolve(value, user, **kwargs),
        )
    result = _export(scope, path)
    assert "error" in result and "file_id" not in result


def test_desktop_bridge_previews_pinned_html_through_http(local_project, db_session, monkeypatch):
    monkeypatch.setattr("core.auth.backend.settings", replace(settings, auth=replace(settings.auth, mode="session")))
    monkeypatch.setenv("HUGAGENT_DESKTOP_BRIDGE_SECRET", "fixture-only-bridge")
    monkeypatch.delenv("HUGAGENT_CAPS_ROOT", raising=False)
    source, scope = local_project
    db_session.query(UserShadow).filter_by(user_id="pin-user").one().user_center_id = "preview-cloud-user"
    db_session.commit()
    html = source.with_suffix(".html")
    html.write_text("<!doctype html><meta charset='utf-8'><h1>本机预览</h1>", encoding="utf-8")
    fid = _pin_id(scope, html)
    app = make_api_app(files.router, db_session=db_session, monkeypatch=monkeypatch)
    headers = _bridge_headers("preview-cloud-user", "Preview user")
    with TestClient(app) as client:
        assert client.get(f"/files/{fid}/local-path", headers=headers).status_code == 200
        response = client.get(f"/files/{fid}?inline=1", headers=headers)
        assert response.status_code == 200 and "本机预览" in response.text
        assert response.headers["content-type"].startswith("text/html")
        assert client.get(f"/files/{fid}?inline=1", headers={**headers, "Cookie": "jx_session=expired-cloud-cookie"}).status_code == 200
        assert client.get(f"/files/{fid}?inline=1").status_code == 401
        assert client.get(f"/files/{fid}?inline=1", headers={**headers, "x-desktop-bridge": "wrong"}).status_code == 401
        assert client.get(f"/files/{fid}?inline=1", headers=_bridge_headers("another-cloud-user", "Other user")).status_code == 403
        monkeypatch.delenv("HUGAGENT_DESKTOP_BRIDGE_SECRET")
        assert client.get(f"/files/{fid}?inline=1", headers=headers).status_code == 401


@pytest.mark.parametrize("bound_project", [False, True])
def test_pin_session_file_without_export(local_project, monkeypatch, tmp_path, bound_project):
    _, scope = local_project
    root = _session_dir(monkeypatch, tmp_path)
    source = root / "index.html"
    source.write_text("<h1>session output</h1>")
    result = _pin(scope if bound_project else None, session_id="pin-chat", file_paths=[str(source)])
    assert result["ok"] and len(result["pinned"]) == 1
    assert Path(get_artifact(result["pinned"][0]["file_id"])["path"]).read_text() == "<h1>session output</h1>"
    assert source.exists()


@pytest.mark.parametrize("case", ["missing", "directory", "other-session", "symlink", "too-large", "cloud"])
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
        monkeypatch.setattr(importlib.import_module("core.config.settings"), "settings", replace(settings, sandbox=replace(settings.sandbox, artifact_max_bytes=3)))
    elif case == "cloud":
        source.write_text("cloud")
        monkeypatch.setattr("core.config.local_mode.local_mode_enabled", lambda: False)
    result = _pin(None, session_id="pin-chat", file_paths=[str(source)])
    assert result["ok"] is False and result["pinned"] == [] and len(result["failed"]) == 1 and workspace.get_pinned() == []


def test_session_relative_delivery_reports_partial_failure(local_project, monkeypatch, tmp_path):
    root = _session_dir(monkeypatch, tmp_path)
    source = root / "output.txt"
    source.write_text("delivered")
    result = _pin(None, session_id="pin-chat", file_paths=["output.txt", "missing.txt"])
    assert result["ok"] is True and len(result["pinned"]) == 1 and len(result["failed"]) == 1
    source.unlink()
    assert get_artifact(result["pinned"][0]["file_id"]) is None

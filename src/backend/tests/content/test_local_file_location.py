"""Native file actions resolve authorized, persistent paths through HTTP."""

from dataclasses import replace

import pytest
from api.routes import files
from api.routes.v1 import projects
from core.foundation.auth.backend import get_current_user
from core.foundation.config import settings as settings_module
from core.foundation.db.models import Artifact, Project, UserShadow
from core.workspace.files.storage import factory
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from tests.http_support import make_api_app, make_user

LOCATION = "/files/report/local-path"
PROJECT = "/v1/projects/local-project/local-files"


def _set_profile(monkeypatch, profile):
    settings = settings_module.settings
    deploy = replace(settings.deploy, profile=profile)
    monkeypatch.setattr(settings_module, "settings", replace(settings, deploy=deploy))


@pytest.fixture
def local_files(tmp_path, monkeypatch, db_session):
    """``get(url, user, **params)`` and the owner's report, stored on this machine."""
    monkeypatch.setattr(factory.process_state(), "storage_instance", None)
    monkeypatch.setenv("STORAGE_TYPE", "local")
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path))
    _set_profile(monkeypatch, "local")
    report = tmp_path / "artifacts" / "年度 报告.pdf"
    report.parent.mkdir()
    report.write_bytes(b"%PDF-test")
    db_session.add_all([UserShadow(user_id=user, username=user) for user in ("owner", "other")])
    db_session.flush()
    db_session.add(
        Artifact(
            artifact_id="report",
            user_id="owner",
            type="document",
            title="Report",
            filename=report.name,
            size_bytes=9,
            mime_type="application/pdf",
            storage_key="artifacts/" + report.name,
        )
    )
    db_session.add(
        Project(
            project_id="local-project",
            name="Local",
            kind="local",
            owner_user_id="owner",
            extra_data={"local": {"path": str(report.parent)}},
        )
    )
    db_session.commit()

    def authenticate(request: Request):
        user_id = request.headers.get("x-test-user")
        if not user_id:
            raise HTTPException(status_code=401, detail="Login required")
        return make_user(user_id)

    app = make_api_app(
        files.router, projects.router, db_session=db_session, monkeypatch=monkeypatch
    )
    app.dependency_overrides[get_current_user] = authenticate
    with TestClient(app) as client:

        def get(url, user="owner", **params):
            headers = {"x-test-user": user} if user else {}
            return client.get(url, params=params, headers=headers)

        yield get, report


def test_local_file_location_is_the_original_and_owner_only(local_files):
    get, report = local_files
    response = get(LOCATION)
    assert response.status_code == 200
    assert response.json() == {"path": str(report), "folder_path": str(report.parent)}
    assert sorted(report.parent.iterdir()) == [report]
    assert get(LOCATION, user=None).status_code == 401
    assert get(LOCATION, user="other").status_code == 403


def test_local_file_location_denies_cloud_and_missing_files(local_files, monkeypatch):
    get, report = local_files
    report.unlink()
    assert get(LOCATION).status_code == 404
    _set_profile(monkeypatch, "")
    response = get(LOCATION)
    assert response.status_code == 404
    assert str(report) not in response.text


def test_local_file_location_does_not_follow_storage_symlink_outside_root(
    local_files, tmp_path_factory
):
    get, report = local_files
    outside = tmp_path_factory.mktemp("outside") / "private.pdf"
    outside.write_bytes(b"private")
    report.unlink()
    report.symlink_to(outside)
    assert get(LOCATION).status_code == 404


def test_project_file_location_reuses_project_access_and_path_containment(local_files):
    get, report = local_files
    url = PROJECT + "/location"
    response = get(url, path=report.name)
    assert response.status_code == 200
    assert response.json()["data"] == {"path": str(report), "folder_path": str(report.parent)}
    assert get(url, user=None, path=report.name).status_code == 401
    assert get(url, user="other", path=report.name).status_code == 404
    assert get(url, path="../../outside").status_code == 403


def test_project_office_preview_renders_the_original_file(local_files, monkeypatch, tmp_path):
    get, report = local_files
    doc = report.with_suffix(".docx")
    doc.write_bytes(b"original")
    work = tmp_path / "work"
    work.mkdir()

    def render(source_path, _file_id, _convert):
        assert source_path == str(doc)
        (work / "preview.pdf").write_bytes(b"%PDF-1.4")
        return str(work / "preview.pdf"), str(work)

    monkeypatch.setattr(files, "cached_office_pdf", render)
    url = PROJECT + "/raw/preview"
    response = get(url, path=doc.name, format="pdf")
    assert response.headers["content-type"] == "application/pdf"
    assert response.content == b"%PDF-1.4"
    assert doc.read_bytes() == b"original" and not work.exists()
    assert get(url, user="other", path=doc.name, format="pdf").status_code == 404

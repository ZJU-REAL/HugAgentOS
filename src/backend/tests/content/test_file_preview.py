"""Office previews and direct downloads of the /files routes."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from api.routes import files as file_routes
from core.workspace.files.content.office import find_libreoffice_binary
from core.workspace.files.content.office_preview_cache import cached_office_pdf
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.testclient import TestClient
from tests.http_support import make_user


def _preview(monkeypatch, name):
    item = {"name": name, "mime_type": "", "size": 1024, "metadata": {"user_id": "alice"}}
    monkeypatch.setattr(file_routes, "_load_artifact_item", lambda file_id, db: item)
    monkeypatch.setattr(file_routes, "_record_audit", lambda **_: None)
    tasks = BackgroundTasks()
    response = file_routes.preview_file(
        file_id="file_1", background_tasks=tasks, format="pdf", user=make_user("alice"),
        db=SimpleNamespace(commit=lambda: None),
    )
    return response, tasks


def test_powerpoint_preview_is_converted_and_its_work_folder_cleaned(monkeypatch, tmp_path):
    source = tmp_path / "deck.pptx"
    source.write_bytes(b"synthetic unique preview cache source")

    def soffice(command, **_kwargs):
        assert command[0] == "/usr/bin/soffice"
        outdir = Path(command[command.index("--outdir") + 1])
        (outdir / f"{Path(command[-1]).stem}.pdf").write_bytes(b"%PDF-1.4\n")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(file_routes, "find_libreoffice_binary", lambda: "/usr/bin/soffice")
    monkeypatch.setattr(file_routes.subprocess, "run", soffice)
    monkeypatch.setattr(file_routes, "_prepare_local_file", lambda **kwargs: str(source))
    monkeypatch.setattr(
        file_routes,
        "cached_office_pdf",
        lambda path, fid, convert: cached_office_pdf(
            path, fid, convert, root=tmp_path / "cache", version="test"
        ),
    )
    response, tasks = _preview(monkeypatch, "季度汇报.pptx")
    assert response.media_type == "application/pdf"
    assert response.filename == "季度汇报.pdf"
    assert Path(response.path).read_bytes() == b"%PDF-1.4\n"
    [cleanup] = tasks.tasks
    cleanup.func(*cleanup.args)
    assert not Path(response.path).exists()


def test_missing_libreoffice_explains_how_to_install_it(monkeypatch, tmp_path):
    monkeypatch.setattr(file_routes, "find_libreoffice_binary", lambda: None)
    with pytest.raises(RuntimeError, match="重新运行一键安装器"):
        file_routes._convert_office_to_pdf(str(tmp_path / "deck.pptx"), "ppt")


@pytest.mark.parametrize(
    ("name", "mime_type", "previewable"),
    [
        ("旧版合同.doc", "application/msword", True),
        ("notes.rtf", "application/rtf", True),
        ("draft.odt", "application/vnd.oasis.opendocument.text", True),
        ("deck.odp", "application/vnd.oasis.opendocument.presentation", True),
        ("unnamed", "application/msword", True),
        ("data.xlsx", "", False),
    ],
)
def test_which_documents_are_previewable(name, mime_type, previewable):
    item = {"name": name, "mime_type": mime_type}
    assert bool(file_routes._is_office_previewable(item)) is previewable


def test_preview_rejects_other_files(monkeypatch):
    with pytest.raises(HTTPException) as error:
        _preview(monkeypatch, "report.pdf")
    assert error.value.status_code == 400


def test_legacy_doc_converts_to_pdf_with_libreoffice(tmp_path):
    """Binary Word (.doc) cannot be parsed by docx-preview; the server must render it."""
    libreoffice = find_libreoffice_binary()
    if not libreoffice:
        pytest.skip("LibreOffice is not installed")
    source = tmp_path / "legacy.txt"
    source.write_text("Legacy Word document", encoding="utf-8")
    profile = f"-env:UserInstallation={(tmp_path / 'profile').as_uri()}"
    convert = ["--headless", "--convert-to", "doc:MS Word 97", "--outdir", str(tmp_path)]
    subprocess.run(
        [libreoffice, profile, *convert, str(source)], check=True, capture_output=True, timeout=120
    )
    doc = tmp_path / "legacy.doc"
    assert doc.read_bytes()[:8] == bytes.fromhex("d0cf11e0a1b11ae1")  # OLE2 container, not OOXML
    pdf_path, temp_dir = file_routes._convert_office_to_pdf(str(doc), "doc_1")
    try:
        assert Path(pdf_path).read_bytes().startswith(b"%PDF")
    finally:
        file_routes._cleanup_path(temp_dir)


def test_direct_download_supports_range_for_media_seeking(tmp_path):
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"0123456789")
    item = {"name": "clip.mp4", "mime_type": "video/mp4", "path": str(media)}
    app = FastAPI()

    @app.get("/clip")
    def clip(background_tasks: BackgroundTasks):
        return file_routes._build_direct_download_response(
            item=item, file_id="clip", inline=True, background_tasks=background_tasks
        )

    with TestClient(app) as client:
        assert client.get("/clip").headers["accept-ranges"] == "bytes"
        partial = client.get("/clip", headers={"Range": "bytes=6-"})
    assert (partial.status_code, partial.content) == (206, b"6789")
    assert partial.headers["content-range"] == "bytes 6-9/10"
    assert partial.headers["content-disposition"].startswith("inline")

from core.workspace.files.artifacts.refs import extract_file_refs


def _artifact(file_id, name, mime_type, size):
    return {
        "file_id": file_id,
        "name": name,
        "url": f"/files/{file_id}",
        "mime_type": mime_type,
        "size": size,
    }


def test_extract_file_refs_reads_flat_and_nested_artifacts_once():
    pdf = _artifact("pdf_1", "resume.pdf", "application/pdf", 1024)
    image = _artifact("img_1", "cover.png", "image/png", 256)
    refs = [{**item, "storage_key": None} for item in (pdf, image)]
    assert extract_file_refs({"stdout": "done", "artifacts": [pdf, image]}) == refs
    assert extract_file_refs({"result": {"artifacts": [pdf, pdf]}}) == refs[:1]

"""Raw-byte attachment reads verify ``user_id`` ownership before touching storage.

Attachment ``file_id`` values come from the client (``request.attachments``), so
``download_artifact_bytes`` must refuse another user's artifact instead of
materialising its bytes (image base64) into the agent's context.
"""

import base64
from types import SimpleNamespace

import pytest
from core.agent.context.additions import file_context
from core.workspace.files import artifact_bytes
from core.workspace.files.artifacts import reader


@pytest.fixture
def downloads(monkeypatch):
    """Storage keys read; only ``owner`` can load the artifact's metadata."""
    keys = []
    storage = SimpleNamespace(download_bytes=lambda key: keys.append(key) or b"artifact-bytes")
    monkeypatch.setattr("core.workspace.files.storage.get_storage", lambda: storage)
    monkeypatch.setattr(reader, "resolve_artifact_storage", lambda fid, name="file": (fid, name))
    monkeypatch.setattr(
        reader,
        "load_artifact_meta",
        lambda fid, user_id=None: {"file_id": fid} if user_id == "owner" else None,
    )
    return keys


@pytest.mark.parametrize("user_id,allowed", [("attacker", False), ("owner", True), (None, True)])
def test_only_the_owner_or_a_trusted_caller_reads_the_bytes(downloads, user_id, allowed):
    out = artifact_bytes.download_artifact_bytes("ua_img", "x.png", "test", user_id=user_id)
    assert out == (b"artifact-bytes" if allowed else None)
    assert downloads == (["ua_img"] if allowed else [])


def test_fetch_image_base64_goes_through_the_gate(downloads):
    image = {"file_id": "ua_img", "name": "a.png", "mime_type": "image/png"}
    assert file_context.fetch_image_base64(image, user_id="attacker") is None and downloads == []
    encoded = base64.b64encode(b"artifact-bytes").decode()
    assert encoded in str(file_context.fetch_image_base64(image, user_id="owner"))

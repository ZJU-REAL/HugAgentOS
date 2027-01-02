"""Attachments enter a request as file_id handles; nothing blocks the event loop.

Regression for "streaming stopped working": attaching an 8 MB PDF froze the whole backend
for 79 seconds because the attachment hook parsed it inline.
"""

import asyncio
import time
from types import SimpleNamespace

import pytest
from core.agent.context.additions import attachment_hook
from core.agent.context.additions.file_context import build_file_context
from core.workspace.files import artifact_bytes as shared_artifact_bytes
from core.workspace.files.artifacts import reader as artifact_reader
from core.workspace.files.content.parsers import file_parser
from tests.orchestration.hook_support import inject_attachments


def test_attachment_schema_discards_legacy_content_and_download_url():
    from core.chat.schemas import AttachmentItem

    item = AttachmentItem.model_validate(
        {
            "name": "large.txt",
            "mime_type": "text/plain",
            "file_id": "ua_123",
            "content": "must not enter the request context",
            "download_url": "/files/ua_123",
        }
    )

    assert item.model_dump() == {
        "name": "large.txt",
        "mime_type": "text/plain",
        "file_id": "ua_123",
    }


def test_file_context_injects_handles_without_reading_files(monkeypatch):
    def must_not_run(*args, **kwargs):
        raise AssertionError("attachment context must not download or parse files")

    monkeypatch.setattr(artifact_reader, "fetch_parsed_text", must_not_run)
    monkeypatch.setattr(shared_artifact_bytes, "download_artifact_bytes", must_not_run)
    monkeypatch.setattr(file_parser, "parse_file", must_not_run)

    context = build_file_context(
        [
            {"name": "report.pdf", "mime_type": "application/pdf", "file_id": "ua_pdf"},
            {
                "name": "large.xlsx",
                "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "file_id": "ua_sheet",
            },
            {"name": "photo.png", "mime_type": "image/png", "file_id": "ua_img"},
        ]
    )

    assert "- report.pdf  (file_id: ua_pdf, MIME: application/pdf)" in context
    assert "file_id: ua_sheet" in context
    assert "ua_img" not in context
    assert "read_artifact" in context
    assert "正文尚未读取" in context


def test_file_context_flags_a_missing_file_id_and_skips_images():
    context = build_file_context([{"name": "orphan.txt", "mime_type": "text/plain"}])
    assert "orphan.txt" in context and "缺少 file_id" in context
    assert build_file_context([{"name": "a.png", "mime_type": "image/png", "file_id": "a"}]) == ""


@pytest.mark.asyncio
async def test_native_image_injection_does_not_block_the_event_loop(monkeypatch):
    """On S3/OSS deployments each image is a network round trip plus base64 encoding."""

    def slow_images(image_files, user_id):
        time.sleep(0.5)
        return [{"type": "text", "text": "images-injected"}]

    monkeypatch.setattr(attachment_hook, "supports_native_images", lambda state: True)
    monkeypatch.setattr(attachment_hook, "native_image_content", slow_images)
    image = {"file_id": "ua_img", "name": "a.png", "mime_type": "image/png"}
    state = SimpleNamespace(uploaded_files=[image], historical_files=[], user_id="u", context=[])

    injection = asyncio.create_task(inject_attachments(SimpleNamespace(state=state)))
    ticks = 0
    while not injection.done():
        await asyncio.sleep(0.01)
        ticks += 1
    await injection
    assert "images-injected" in str([message.content for message in state.context])
    # About 50 ticks when the loop is free; one or two when it is blocked.
    assert ticks >= 10

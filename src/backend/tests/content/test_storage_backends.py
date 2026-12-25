"""Storage backends (local, S3 with a fake client), key generation and the factory."""

from unittest.mock import MagicMock

import boto3
import pytest
from core.files.storage import (
    LocalStorageBackend,
    S3StorageBackend,
    generate_storage_key,
    get_storage,
    get_storage_backend,
    get_storage_category_for_resource,
)
from core.files.storage.factory import process_state
from core.infra.exceptions import StorageError


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "storage"))
    monkeypatch.setenv("STORAGE_TYPE", "local")
    return LocalStorageBackend()


@pytest.fixture
def s3_client(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: client)
    monkeypatch.setenv("S3_BUCKET", "test-bucket")
    monkeypatch.setenv("S3_REGION", "us-east-1")
    monkeypatch.delenv("S3_CDN_DOMAIN", raising=False)
    return client


def test_local_files_round_trip_and_delete(local, tmp_path):
    key = "test/user_001/uploaded.txt"
    source, dest = tmp_path / "source.txt", tmp_path / "out" / "downloaded.txt"
    source.write_bytes(b"from disk")
    local.upload(str(source), key)
    local.download(key, str(dest))
    assert dest.read_bytes() == local.download_bytes(key) == b"from disk"
    assert local.generate_presigned_url(key).startswith("file://")
    local.delete(key)
    assert not local.exists(key)
    with pytest.raises(StorageError) as error:
        local.download_bytes(key)
    assert "not found" in str(error.value.data.get("error", "")).lower()


def test_local_rejects_path_traversal(local, tmp_path):
    with pytest.raises(StorageError):
        local.upload_bytes(b"x", "../../../etc/passwd")
    assert not (tmp_path / "etc").exists()


def test_s3_upload_and_presigned_url(s3_client, monkeypatch):
    signed = "https://test-bucket.s3.amazonaws.com/path/file.txt?X-Amz-Signature=abc"
    s3_client.generate_presigned_url.return_value = signed
    storage = S3StorageBackend()
    storage.upload_bytes(b"s3 content", "path/file.txt")
    s3_client.put_object.assert_called_once_with(
        Bucket="test-bucket", Key="path/file.txt", Body=b"s3 content"
    )
    assert storage.generate_presigned_url("path/file.txt", expires_in=60) == signed
    assert s3_client.generate_presigned_url.call_args.kwargs["ExpiresIn"] == 60
    monkeypatch.setenv("S3_CDN_DOMAIN", "cdn.example.com")
    url = S3StorageBackend().generate_presigned_url("path/file.txt")
    assert url == "https://cdn.example.com/path/file.txt?X-Amz-Signature=abc"


@pytest.mark.parametrize("filename", ["../../../etc/passwd", "report (final) [2024].pdf"])
def test_storage_key_layout_and_filename(filename):
    parts = generate_storage_key(
        env="prod", user_id="u", category="artifacts", filename=filename, chat_id="chat"
    ).split("/")
    assert parts[:-1] == ["prod", "artifacts", "u", "chat"]
    assert ".." not in parts[-1] and not set("()[] ") & set(parts[-1])


def test_category_mapping():
    kinds = ("artifact", "kb_document", "upload", "unknown")
    categories = [get_storage_category_for_resource(kind) for kind in kinds]
    assert categories == ["artifacts", "kb_documents", "uploads", "uploads"]


def test_factory_selects_backend_by_storage_type(local, monkeypatch, s3_client):
    monkeypatch.setattr(process_state(), "storage_instance", None)
    assert isinstance(get_storage(), LocalStorageBackend) and get_storage() is get_storage()
    monkeypatch.setenv("STORAGE_TYPE", "s3")
    assert isinstance(get_storage_backend(), S3StorageBackend)
    monkeypatch.setenv("STORAGE_TYPE", "ftp")
    with pytest.raises(ValueError):
        get_storage_backend()

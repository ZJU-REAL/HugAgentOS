"""An unreachable or forbidden store must never look like a missing object."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from core.foundation.infra.exceptions import StorageError
from core.workspace.files.storage.local import LocalStorageBackend
from core.workspace.files.storage.oss import OSSStorageBackend
from core.workspace.files.storage.s3 import S3StorageBackend


def _raising(error):
    def call(*args, **kwargs):
        raise error

    return call


def test_oss_timeout_is_not_reported_as_a_missing_object():
    storage = object.__new__(OSSStorageBackend)
    storage.bucket = SimpleNamespace(object_exists=_raising(RuntimeError("timeout")))
    storage.key_prefix = ""
    storage._oss2 = SimpleNamespace(exceptions=SimpleNamespace(OssError=RuntimeError))
    with pytest.raises(StorageError):
        storage.exists("artifacts/file")


@pytest.mark.parametrize("code", ["404", "403", "500"])
def test_s3_distinguishes_absence_from_permission_or_server_failure(code):
    class ClientFailure(Exception):
        response = {"Error": {"Code": code}}

    storage = object.__new__(S3StorageBackend)
    storage.s3_client = SimpleNamespace(head_object=_raising(ClientFailure()))
    storage.bucket = "test"
    storage.ClientError = ClientFailure
    if code == "404":
        assert storage.exists("file") is False
    else:
        with pytest.raises(StorageError):
            storage.exists("file")


def test_local_io_failure_is_not_reported_as_a_missing_object(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path))
    storage = LocalStorageBackend()
    with monkeypatch.context() as boundary:
        boundary.setattr(Path, "stat", _raising(PermissionError("access denied")))
        with pytest.raises(StorageError):
            storage.exists("artifacts/file")

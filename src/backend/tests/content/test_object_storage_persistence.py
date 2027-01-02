"""Durability without an application volume, including remote-write failures."""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
from api.routes.v1.content import router
from core.capabilities.catalog import loader, switches
from core.workspace.files.artifacts import lookup, store
from core.workspace.files.storage.entries import StorageEntry
from core.workspace.site_content import public_assets
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker
from tests.db_support import share_factory
from tests.http_support import make_api_client


class Objects:
    """A bucket; ``fail`` makes every call raise as if it were unreachable."""

    def __init__(self):
        self.stored = {}
        self.fail = False
        self.downloads = []

    @property
    def objects(self):
        if self.fail:
            raise ConnectionError("isolated object storage failure")
        return self.stored

    def upload_bytes(self, content, key):
        self.objects[key] = content
        return key

    def exists(self, key):
        return key in self.objects

    def download_bytes(self, key):
        return self.objects[key]

    def download(self, key, path):
        self.downloads.append(key)
        Path(path).write_bytes(self.objects[key])

    def stat_object(self, key):
        if key not in self.objects:
            return None
        return StorageEntry(
            name=Path(key).name,
            key=key,
            size=len(self.objects[key]),
            modified_at=datetime(2026, 10, 27, tzinfo=timezone.utc),
            etag=hashlib.md5(self.objects[key]).hexdigest(),
        )


@pytest.fixture
def objects(tmp_path, monkeypatch):
    backend = Objects()
    monkeypatch.setenv("STORAGE_TYPE", "s3")
    monkeypatch.setattr(store, "_STORE_DIR", tmp_path / "records")
    monkeypatch.setattr(store.process_state(), "known_buckets", set())
    monkeypatch.setattr("core.workspace.files.storage.get_storage", lambda: backend)
    monkeypatch.setattr(public_assets, "get_storage", lambda: backend)
    monkeypatch.setattr(public_assets, "_cache_root", lambda: tmp_path / "asset-cache")
    return backend


@pytest.fixture
def client():
    with make_api_client(router) as client:
        yield client


def _publish(content, kind="manual", name="manual.pdf"):
    return public_assets.upload(kind, name, content).removeprefix("/api")


def test_failed_record_write_is_reported_and_keeps_the_last_durable_record(objects):
    objects.fail = True
    with pytest.raises(ConnectionError):
        store.write_record({"file_id": "aa11", "name": "old", "storage_key": "artifacts/aa11"})
    assert not store._record_path("aa11").exists()
    objects.fail = False
    store.write_record({"file_id": "aa11", "name": "old", "storage_key": "artifacts/aa11"})
    objects.fail = True
    with pytest.raises(ConnectionError):
        store.write_record({"file_id": "aa11", "name": "new", "storage_key": "artifacts/aa11"})
    assert store.read_local_record("aa11")["name"] == "old"


def test_artifact_record_recovers_in_a_new_empty_container(objects, tmp_path, monkeypatch):
    result = store.save_artifact_bytes(content=b"durable bytes", name="test.txt", extension="txt")
    monkeypatch.setattr(store, "_STORE_DIR", tmp_path / "new-container")
    restored = lookup.get_artifact(result["file_id"])
    assert restored == result
    assert objects.download_bytes(restored["storage_key"]) == b"durable bytes"


def test_cold_read_propagates_outage_and_rejects_wrong_record_identity(objects):
    objects.fail = True
    with pytest.raises(ConnectionError):
        lookup.get_artifact("aa11")
    objects.fail = False
    objects.stored[store._record_oss_key("aa11")] = json.dumps({"file_id": "../escape"}).encode()
    with pytest.raises(ValueError):
        lookup.get_artifact("aa11")
    assert lookup.get_artifact("../escape") is None


def test_public_asset_ranges_reuse_one_download_until_the_object_changes(objects, client, tmp_path):
    url = _publish(b"%PDF-1.7 first version")
    assert public_assets.manual_info()["url"].endswith(url)
    for start in range(0, 20, 4):
        response = client.get(url, headers={"Range": f"bytes={start}-{start + 3}"})
        assert response.status_code == 206
        assert response.content == b"%PDF-1.7 first version"[start : start + 4]
        assert response.headers["content-range"] == f"bytes {start}-{start + 3}/22"
    assert len(objects.downloads) == 1
    _publish(b"%PDF-1.7 second version!")
    assert client.get(url).content == b"%PDF-1.7 second version!"
    assert len(objects.downloads) == 2
    # Only the current version is kept in the disposable cache.
    assert len(list((tmp_path / "asset-cache").iterdir())) == 1


def test_public_asset_survives_version_swap_and_cache_removal_mid_response(
    objects, client, tmp_path, monkeypatch
):
    url = _publish(b"%PDF-1.7 document body")
    real_link, calls = os.link, []

    def link(source, target):
        calls.append(source)
        if len(calls) == 1:  # another request replaced the cached version just now
            Path(source).unlink()
        return real_link(source, target)

    monkeypatch.setattr(public_assets.os, "link", link)
    response = client.get(url)
    assert response.status_code == 200 and response.content == b"%PDF-1.7 document body"
    assert len(calls) == 2
    # Per-response links are removed once sent; only the cached version remains.
    [cached] = (tmp_path / "asset-cache").iterdir()
    assert not cached.name.startswith(".serving-")


def test_public_asset_policies_keep_pdf_viewable_and_svg_inert(objects, client):
    pdf = client.get(_publish(b"%PDF-1.7 document"))
    svg_body = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
    svg = client.get(_publish(svg_body, "page_config", "logo_123456789abc.svg"))
    assert "content-security-policy" not in pdf.headers
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["cache-control"] == "no-cache"
    assert svg.headers["content-security-policy"].startswith("sandbox")
    assert svg.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("artifacts", "aa11"),
        ("manual", "other.pdf"),
        ("page_config", "../secrets.json"),
        ("page_config", "logo_bad.svg"),
    ],
)
def test_public_assets_reject_arbitrary_bucket_keys(objects, kind, name):
    with pytest.raises(HTTPException) as error:
        public_assets.response(kind, name)
    assert error.value.status_code == 404


def test_asset_upload_propagates_storage_failure(objects):
    objects.fail = True
    with pytest.raises(ConnectionError):
        _publish(b"image", "page_config", "logo_123456789abc.png")


@pytest.fixture
def absent_catalog(tmp_path, monkeypatch):
    """Object storage deployments have no catalog file."""
    monkeypatch.setenv("STORAGE_TYPE", "s3")
    path = tmp_path / "absent.json"
    monkeypatch.setattr(loader, "_CATALOG_PATH", path)
    loader.invalidate_catalog_cache()
    yield path
    loader.invalidate_catalog_cache()


def test_catalog_choices_survive_cache_and_local_file_loss(db_session, absent_catalog, monkeypatch):
    share_factory(monkeypatch, sessionmaker(bind=db_session.get_bind()))
    skills = [{"id": "a", "enabled": True}, {"id": "b", "enabled": True}]
    defaults = {"skills": skills, "agents": [], "mcp": [], "kb": []}
    monkeypatch.setattr(loader, "_repository_defaults", lambda: (defaults, True))
    switches.set_enabled("skills", "a", False)
    switches.reorder_items("skills", ["b", "a"])
    loader.invalidate_catalog_cache()
    listed = loader.load_catalog(include_runtime_details=False)["skills"]
    assert [(item["id"], item["enabled"]) for item in listed] == [("b", True), ("a", False)]
    assert not absent_catalog.exists()


def test_catalog_db_outage_does_not_fall_back_to_ephemeral_write(absent_catalog, monkeypatch):
    def unavailable():
        raise ConnectionError("isolated database failure")

    share_factory(monkeypatch, unavailable)
    with pytest.raises(ConnectionError):
        loader.write_catalog({"skills": []})
    assert not absent_catalog.exists()

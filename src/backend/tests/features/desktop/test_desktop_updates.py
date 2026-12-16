import hashlib
import gzip
import io
import plistlib
import tarfile
import json
import re
from fastapi import FastAPI
from fastapi.testclient import TestClient
from features.desktop.api.desktop import router


def test_single_manifest_serves_only_the_requested_platform(tmp_path, monkeypatch):
    # Without an index the server reads one multi-platform latest.json (e.g. a CE GitHub release's).
    monkeypatch.setenv("DESKTOP_RELEASE_DIR", str(tmp_path))
    (tmp_path / "latest.json").write_text(json.dumps({
        "version": "0.5.64", "platforms": {
            "windows-x86_64": {"url": "client.exe", "signature": "signature"},
            "darwin-aarch64": {"url": "https://cdn.example/client.app.tar.gz", "signature": "mac"},
        }
    }))
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        manifest = client.get("/v1/desktop/latest.json?target=windows&arch=x86_64").json()
        assert manifest["platforms"] == {"windows-x86_64": {
            "url": "http://testserver/api/v1/desktop/download/client.exe", "signature": "signature",
        }}
        mac = client.get("/v1/desktop/latest.json?target=darwin&arch=aarch64").json()
        assert mac["platforms"]["darwin-aarch64"]["url"] == "https://cdn.example/client.app.tar.gz"
        assert client.get("/v1/desktop/latest.json?target=linux&arch=aarch64").status_code == 204
        # Every supported client names its platform; a request without one gets no update.
        assert client.get("/v1/desktop/latest.json").status_code == 204
        assert client.get("/v1/desktop/latest.json?target=windows").status_code == 204

import subprocess
import sys
from pathlib import Path

PUBLISH = Path(__file__).resolve().parents[5] / "desktop" / "scripts" / "publish-desktop.py"


def artifact_name(version, target):
    if target.startswith("darwin"):
        return "client.app.tar.gz"
    if target.startswith("linux"):
        # electron-builder names the UOS package after the product, spaces included.
        return f"Example UOS_{version}_uos1070_arm64.deb"
    return f"client_{version}-setup.exe"


def artifact_bytes(version, target):
    payload = f"{version}-{target}".encode()
    if not target.startswith("darwin"):
        return payload
    result = io.BytesIO()
    with gzip.GzipFile(fileobj=result, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as archive:
            for name, data in {
                "Client.app/Contents/Info.plist": plistlib.dumps({"CFBundleShortVersionString": version}),
                "Client.app/Contents/MacOS/client": payload,
            }.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
    return result.getvalue()


def publish(directory, bundle, version, target):
    bundle.mkdir(exist_ok=True)
    name = artifact_name(version, target)
    for child in bundle.iterdir():
        child.unlink()
    (bundle / name).write_bytes(artifact_bytes(version, target))
    (bundle / (name + ".sig")).write_text("fixture-signature")
    return subprocess.run([
        sys.executable, str(PUBLISH), "--version", version, "--target", target,
        "--bundle", str(bundle), "--local-dir", str(directory),
    ], capture_output=True, text=True)


def test_staggered_publication_preserves_platforms(tmp_path, monkeypatch):
    directory, bundle = tmp_path / "release", tmp_path / "bundle"
    monkeypatch.setenv("DESKTOP_RELEASE_DIR", str(directory))
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        def release(target):
            os_name, arch = target.split("-", 1)
            r = client.get("/v1/desktop/latest.json", params={"target": os_name, "arch": arch})
            assert r.status_code == 200, r.text
            assert set(r.json()["platforms"]) == {target}
            return r.json()

        for target in ("windows-x86_64", "darwin-aarch64"):
            result = publish(directory, bundle, "0.5.69", target)
            assert result.returncode == 0, result.stderr
        old_mac_url = release("darwin-aarch64")["platforms"]["darwin-aarch64"]["url"]

        result = publish(directory, bundle, "0.5.70", "darwin-aarch64")
        assert result.returncode == 0, result.stderr
        assert release("darwin-aarch64")["version"] == "0.5.70"
        assert release("windows-x86_64")["version"] == "0.5.69"
        assert client.get(old_mac_url.replace("/api/", "/")).content == artifact_bytes("0.5.69", "darwin-aarch64")

        result = publish(directory, bundle, "0.5.70", "windows-x86_64")
        assert result.returncode == 0, result.stderr
        for target in ("windows-x86_64", "darwin-aarch64"):
            spec = release(target)["platforms"][target]
            assert client.get(spec["url"].replace("/api/", "/")).content == artifact_bytes("0.5.70", target)
        assert client.get("/v1/desktop/latest.json").status_code == 204
    # The index is the only manifest the publisher writes.
    assert not (directory / "latest.json").exists()
    assert set(json.loads((directory / "release-index.json").read_text())) == {"latest", "versions"}


def test_single_manifest_is_carried_into_the_index_without_relabelling_windows(tmp_path, monkeypatch):
    directory, bundle = tmp_path / "release", tmp_path / "bundle"
    directory.mkdir()
    single = {"version": "0.5.64", "platforms": {
        "windows-x86_64": {"url": "single.exe", "signature": "single-signature"}
    }}
    (directory / "latest.json").write_text(json.dumps(single))
    (directory / "single.exe").write_bytes(b"windows-0.5.64")
    monkeypatch.setenv("DESKTOP_RELEASE_DIR", str(directory))
    result = publish(directory, bundle, "0.5.69", "darwin-aarch64")
    assert result.returncode == 0, result.stderr
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        assert client.get("/v1/desktop/latest.json?target=windows&arch=x86_64").json()["version"] == "0.5.64"
        assert client.get("/v1/desktop/latest.json?target=darwin&arch=aarch64").json()["version"] == "0.5.69"
        assert client.get("/v1/desktop/latest.json?target=darwin&arch=x86_64").status_code == 204


def test_failed_or_conflicting_publication_keeps_the_available_release(tmp_path, monkeypatch):
    directory, bundle = tmp_path / "release", tmp_path / "bundle"
    assert publish(directory, bundle, "0.5.69", "darwin-aarch64").returncode == 0
    before = (directory / "release-index.json").read_bytes()
    (bundle / "client.app.tar.gz").write_bytes(b"changed-content")
    result = subprocess.run([
        sys.executable, str(PUBLISH), "--version", "0.5.69", "--target", "darwin-aarch64",
        "--bundle", str(bundle), "--local-dir", str(directory),
    ], capture_output=True, text=True)
    assert result.returncode != 0
    assert (directory / "release-index.json").read_bytes() == before
    assert publish(directory, bundle, "0.5.68", "darwin-aarch64").returncode != 0
    assert (directory / "release-index.json").read_bytes() == before


def test_uos_package_shares_the_index_and_keeps_its_signed_name(tmp_path, monkeypatch):
    directory, bundle = tmp_path / "release", tmp_path / "bundle"
    monkeypatch.setenv("DESKTOP_RELEASE_DIR", str(directory))
    for target in ("windows-x86_64", "linux-aarch64"):
        assert publish(directory, bundle, "0.5.69", target).returncode == 0
    # publish-uos.mjs checks the package with --plan, so planning and publishing must agree.
    plan = subprocess.run([
        sys.executable, str(PUBLISH), "--version", "0.5.69", "--target", "linux-aarch64",
        "--bundle", str(bundle), "--plan",
    ], capture_output=True, text=True)
    assert plan.returncode == 0, plan.stderr
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        manifest = client.get("/v1/desktop/latest.json?target=linux&arch=aarch64").json()
        spec = manifest["platforms"]["linux-aarch64"]
        name = spec["url"].rsplit("/", 1)[-1]
        assert name == json.loads(plan.stdout)["filename"]
        # The UOS client rejects entries without a hash; the published name needs no escaping.
        assert re.fullmatch(r"[a-f0-9]{64}", spec["sha256"])
        assert " " not in name and "%" not in name and name.endswith(".deb")
        assert spec["size"] == len(b"0.5.69-linux-aarch64")
        assert client.get(spec["url"].replace("/api/", "/")).content == b"0.5.69-linux-aarch64"
        # Without a `.legacy.sig` (publish-uos.mjs always writes one) only the minisign one is published.
        assert spec["signature"] == "fixture-signature"
        assert "minisign_signature" not in spec


def slim_release(tmp_path, runtime_bytes=b"runtime", fingerprint="f" * 64):
    bundle, full, generated = tmp_path / "update", tmp_path / "full", tmp_path / "generated"
    for directory in (bundle, full, generated):
        directory.mkdir(parents=True, exist_ok=True)
    (bundle / "client_1.0.6-update-setup.exe").write_bytes(b"slim")
    (bundle / "client_1.0.6-update-setup.exe.sig").write_text("fixture-signature")
    (full / "client_1.0.6-setup.exe").write_bytes(b"full")
    (generated / "runtime-core.tar.gz").write_bytes(runtime_bytes)
    (generated / "runtime-manifest.json").write_text(json.dumps({
        "schema": 1, "target": "windows-x86_64", "dependency_fingerprint": fingerprint,
        "archive": "runtime-core.tar.gz",
        "archive_sha256": hashlib.sha256(runtime_bytes).hexdigest(),
    }))
    return bundle, full, generated


def publish_slim(directory, bundle, full=None, generated=None, version="1.0.6"):
    extra = (["--installer-bundle", str(full)] if full else []) + (
        ["--runtime-dir", str(generated)] if generated else [])
    return subprocess.run([
        sys.executable, str(PUBLISH), "--version", version, "--target", "windows-x86_64",
        "--bundle", str(bundle), "--local-dir", str(directory), *extra,
    ], capture_output=True, text=True)


def test_slim_update_publishes_its_runtime_and_offline_installer(tmp_path, monkeypatch):
    directory = tmp_path / "release"
    monkeypatch.setenv("DESKTOP_RELEASE_DIR", str(directory))
    bundle, full, generated = slim_release(tmp_path)
    result = publish_slim(directory, bundle, full, generated)
    assert result.returncode == 0, result.stderr
    runtime_name = f"runtime-windows-x86_64-{'f' * 64}"
    # Build reuse (published-runtime.mjs) fetches exactly these two names.
    assert (directory / f"{runtime_name}.tar.gz").read_bytes() == b"runtime"
    assert json.loads((directory / f"{runtime_name}.json").read_text())["dependency_fingerprint"] == "f" * 64
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        spec = client.get("/v1/desktop/latest.json?target=windows&arch=x86_64").json()[
            "platforms"]["windows-x86_64"]
        assert spec["url"].endswith("-update-setup.exe")
        assert spec["runtime"] == {
            "fingerprint": "f" * 64, "sha256": hashlib.sha256(b"runtime").hexdigest(),
            "size": len(b"runtime"), "archive": f"{runtime_name}.tar.gz",
        }
        # The web download page offers the offline installer, rewritten like the update URL.
        assert spec["installer"]["url"].startswith("http")
        assert client.get(spec["installer"]["url"].replace("/api/", "/")).content == b"full"
        assert client.get(f"/v1/desktop/download/{runtime_name}.tar.gz").content == b"runtime"


def test_slim_update_requires_its_runtime_and_reuses_published_bytes(tmp_path):
    directory = tmp_path / "release"
    bundle, full, generated = slim_release(tmp_path)
    assert "--runtime-dir" in publish_slim(directory, bundle, full).stderr
    assert publish_slim(directory, bundle, full, generated).returncode == 0
    # Same fingerprint rebuilt with different bytes would break client verification.
    (bundle / "client_1.0.6-update-setup.exe").rename(bundle / "client_1.0.7-update-setup.exe")
    (bundle / "client_1.0.6-update-setup.exe.sig").rename(bundle / "client_1.0.7-update-setup.exe.sig")
    _, _, rebuilt = slim_release(tmp_path / "rebuilt", runtime_bytes=b"rebuilt")
    result = publish_slim(directory, bundle, full, rebuilt, version="1.0.7")
    assert result.returncode != 0
    assert "HUGAGENT_RUNTIME_SOURCE" in result.stderr
    index = json.loads((directory / "release-index.json").read_text())
    assert index["latest"]["windows-x86_64"]["version"] == "1.0.6"


def test_download_is_resumable_and_handed_to_nginx_only_when_it_asks(tmp_path, monkeypatch):
    directory = tmp_path / "release"
    directory.mkdir()
    (directory / "HugAgentOS_2.0.0_x64-setup.exe").write_bytes(b"installer")
    monkeypatch.setenv("DESKTOP_RELEASE_DIR", str(directory))
    app = FastAPI()
    app.include_router(router)
    url = "/v1/desktop/download/HugAgentOS_2.0.0_x64-setup.exe"
    with TestClient(app) as client:
        # Direct access (desktop local mode, no nginx): the backend sends bytes and honours Range.
        assert client.get(url).content == b"installer"
        resumed = client.get(url, headers={"Range": "bytes=4-"})
        assert resumed.status_code == 206
        assert resumed.content == b"aller"
        # The bundled nginx sets the header; nginx then sends the file from its own mount.
        handed = client.get(url, headers={"X-Desktop-Release-Accel": "1"})
        assert handed.status_code == 200
        assert handed.content == b""
        assert handed.headers["x-accel-redirect"] == "/_desktop_release/HugAgentOS_2.0.0_x64-setup.exe"
        assert handed.headers["content-type"] == "application/octet-stream"
        # Validation still runs before any hand-off.
        assert client.get("/v1/desktop/download/missing.exe",
                          headers={"X-Desktop-Release-Accel": "1"}).status_code == 404
        assert client.get("/v1/desktop/download/..%2Fx",
                          headers={"X-Desktop-Release-Accel": "1"}).status_code == 404

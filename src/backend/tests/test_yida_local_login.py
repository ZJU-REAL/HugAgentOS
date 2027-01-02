"""Verify OAuth subprocess and private CLI resolution in desktop local mode."""
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from core.foundation.config.settings import settings
from integrations.yida import execution


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for the OAuth adapter")
async def test_local_oauth_runs_in_account_workspace(tmp_path, monkeypatch):
    node = shutil.which("node")
    cli = tmp_path / "openyida.js"
    cli.touch()
    monkeypatch.setattr(type(settings.deploy), "is_local", property(lambda _: True))
    monkeypatch.setattr(type(settings.storage), "root", property(lambda _: tmp_path / "storage with spaces"))
    monkeypatch.setattr(execution, "bundled_cli", lambda: (node, str(cli)))
    script = tmp_path / "adapter.cjs"
    script.write_text(
        "console.log(JSON.stringify({cli: process.argv[1], cwd: process.cwd(),"
        " authDir: process.env.OPENYIDA_AUTH_DIR}));",
        encoding="utf-8",
    )
    monkeypatch.setattr(execution, "_OAUTH_SCRIPT", script)
    result = await execution.run_oauth("owner", "status", timeout=5)
    workspace = execution.workspace_dir("owner")
    assert result == {
        "cli": str(cli),
        "cwd": str(workspace),
        "authDir": str(workspace / execution.YIDA_AUTH_SUBDIR),
    }


async def test_local_skill_uses_login_workspace(tmp_path, monkeypatch):
    from integrations.yida.skill_content import adapt

    monkeypatch.setattr(type(settings.deploy), "is_local", property(lambda _: True))
    monkeypatch.setattr(type(settings.storage), "root", property(lambda _: tmp_path / "data with spaces"))
    text = adapt("cd /home/ubuntu/yida-workspace && openyida auth status --json", "owner")
    assert "/home/ubuntu/yida-workspace" not in text
    assert str(execution.workspace_dir("owner")) in text


@pytest.mark.skipif(not os.getenv("HUGAGENT_TEST_PLUGIN_RUNTIME"), reason="Requires staged offline runtime")
async def test_bundled_openyida_oauth_status(tmp_path, monkeypatch):
    root = Path(os.environ["HUGAGENT_TEST_PLUGIN_RUNTIME"]).resolve()
    python = root / ("python/python.exe" if os.name == "nt" else "python/bin/python")
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setattr(type(settings.deploy), "is_local", property(lambda _: True))
    monkeypatch.setattr(execution, "workspace_dir", lambda uid: tmp_path / uid)
    monkeypatch.setenv("PATH", "")
    assert await execution.run_oauth("owner", "status", timeout=5) == {"status": "disconnected"}


@pytest.mark.parametrize("corruption", ["path_escape", "changed_script"])
async def test_corrupt_bundled_runtime_never_uses_host_cli(tmp_path, monkeypatch, corruption):
    root = tmp_path / "runtime"
    binary_dir = root / "python/bin"
    binary_dir.mkdir(parents=True)
    node = root / "node"
    script = root / "yida.js"
    for file in (node, script):
        file.write_text("fixture")
    manifest = {"schema": 1, "node": "node", "openyida": {
        "script": "yida.js", "sha256": hashlib.sha256(script.read_bytes()).hexdigest()}}
    if corruption == "path_escape":
        (tmp_path / "outside").write_text("fixture")
        manifest["node"] = "../outside"
    else:
        script.write_text("changed")
    (root / "plugin-clis.json").write_text(json.dumps(manifest))
    monkeypatch.setattr(sys, "executable", str(binary_dir / "python"))
    monkeypatch.setattr(type(settings.deploy), "is_local", property(lambda _: True))
    assert await execution.run_oauth("owner", "status", timeout=5) == {"status": "unavailable"}

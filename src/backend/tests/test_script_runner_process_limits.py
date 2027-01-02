"""Regression tests for quick-install script-runner process management."""

from __future__ import annotations
from tests.sandbox.runner_client import run_spawn

import asyncio
import signal
import sys
from pathlib import Path

from core.workspace.sandbox.runner import server


def test_only_container_profiles_cap_process_count(monkeypatch):
    """The local runner must not cap every process owned by the login user."""
    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    assert server._subprocess_nproc_limit(["bash"]) is None
    monkeypatch.delenv("DEPLOY_PROFILE")
    assert server._subprocess_nproc_limit(["bash"]) == 128
    assert server._subprocess_nproc_limit(["python3", "job.py"]) == 64


def test_local_safe_path_exposes_venv_and_office_skill_shims(monkeypatch, tmp_path):
    skills_root = tmp_path / "skills"
    monkeypatch.setenv("SANDBOX_SKILLS_DIR", str(skills_root))

    entries = server._local_safe_path_entries()

    assert str(Path(sys.executable).parent) in entries
    for skill_id in server._LOCAL_SKILL_CLI_IDS:
        assert str(skills_root / skill_id / "scripts") in entries


def test_success_uses_file_buffers_and_cleans_background_group(monkeypatch, tmp_path):
    """Inherited stdout descriptors must not turn a successful CLI into a timeout."""
    monkeypatch.setenv("DEPLOY_PROFILE", "local")

    class FakeProcess:
        pid = 43211
        returncode = None

        async def wait(self):
            self.returncode = 0
            return self.returncode

    proc = FakeProcess()
    killed = []

    async def fake_create_subprocess_exec(*args, **kwargs):
        del args
        assert kwargs["stdin"] is not asyncio.subprocess.PIPE
        kwargs["stdin"].seek(0)
        assert kwargs["stdin"].read() == b'{"ok": true}'
        assert kwargs["stdout"] is not asyncio.subprocess.PIPE
        assert kwargs["stderr"] is not asyncio.subprocess.PIPE
        kwargs["stdout"].write(b"completed\n")
        kwargs["stderr"].write(b"warning\n")
        kwargs["stdout"].flush()
        kwargs["stderr"].flush()
        proc.returncode = 0
        return proc

    monkeypatch.setattr(server.asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    monkeypatch.setattr(server.os, "killpg", lambda pid, sig: killed.append((pid, sig)))

    result = asyncio.run(
        run_spawn(["bash", "job.sh"], '{"ok": true}', 1, str(tmp_path))
    )

    assert killed == [(proc.pid, signal.SIGKILL)]
    assert (result["stdout"], result["stderr"], result["exit_code"]) == ("completed\n", "warning\n", 0)


def test_managed_officecli_flushes_every_edit_and_skips_update_locally(tmp_path):
    import os
    import subprocess

    code = """
from fastapi.testclient import TestClient
from core.workspace.sandbox.runner.server import app
with TestClient(app) as client:
    response = client.post('/processes/start', json={
        'script_content': "import os; print(os.getenv('OFFICECLI_SKIP_UPDATE', 'unset'), os.getenv('OFFICECLI_RESIDENT_FLUSH'))",
        'script_name': 'check_env.py', 'language': 'python', 'session_id': 'officecli-env',
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['exit_code'] == 0, result
    print(result['stdout'].strip())
"""
    for profile, expected in (("local", "1 each"), ("docker", "unset each")):
        result = subprocess.check_output(
            [sys.executable, "-c", code],
            env={
                **os.environ,
                "DEPLOY_PROFILE": profile,
                "SANDBOX_RUNNER_TOKEN": "",
                "SCRIPT_RUNNER_WORKSPACE": str(tmp_path / profile),
            },
            text=True,
        )
        assert result.strip().splitlines()[-1] == expected

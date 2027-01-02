"""Which database a process ends up on when the driver is missing, and what an MCP server may hold."""

import os
import subprocess
import sys


def _engine_url(tmp_path, **env):
    code = (
        "import sys; sys.modules['psycopg'] = None; sys.modules['psycopg2'] = None\n"
        "from core.foundation.db.engine import engine; print(engine.url.get_backend_name())"
    )
    return subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path)),
             "DATABASE_URL": "postgresql://u:p@nowhere/db",
             "SQLITE_FALLBACK_URL": f"sqlite:///{tmp_path / 'scratch.db'}", **env},
    )


def test_a_server_without_its_driver_does_not_start(tmp_path):
    result = _engine_url(tmp_path, DEPLOY_PROFILE="docker")
    assert result.returncode != 0 and "psycopg" in result.stderr


def test_a_local_run_without_the_driver_uses_sqlite(tmp_path):
    result = _engine_url(tmp_path, DEPLOY_PROFILE="local")
    assert result.stdout.strip().endswith("sqlite"), result.stderr


def test_mcp_servers_get_a_small_connection_pool(monkeypatch):
    from extensions.mcp_servers import _launcher

    started = {}

    class Process:
        stdout, pid = None, 1

        def __init__(self, command, **options):
            started.update(options["env"])

    monkeypatch.setenv("WORKER_THREADS", "40")
    monkeypatch.setattr(_launcher.subprocess, "Popen", Process)
    _launcher._Child("space_files_mcp", 1).start()
    assert started["WORKER_THREADS"] == "8" and started["PATH"] == os.environ["PATH"]

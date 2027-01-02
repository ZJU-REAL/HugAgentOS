"""The test-only runner observer counts an owner's real OS processes and consumes no output."""

import asyncio
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

TOKEN = "wb19-isolated-control"


async def test_observer_reads_actual_owner_process_without_consuming_output(monkeypatch):
    root = Path(".scratch/workbench-19/actual-observer").resolve()
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("WB19_METRICS_TESTONLY", "1")
    monkeypatch.setenv("SANDBOX_RUNNER_TOKEN", TOKEN)
    monkeypatch.setenv("SCRIPT_RUNNER_WORKSPACE", str(root))
    from core.workspace.sandbox.runner import server

    monkeypatch.setattr(server, "_AUTH_TOKEN", TOKEN)
    monkeypatch.setattr(server.app.router, "routes", list(server.app.routes))
    fixture = "tests.features.workbench.workbench_observed_runner_fixture"
    monkeypatch.delitem(sys.modules, fixture, raising=False)
    observer = importlib.import_module(fixture)

    async def start():
        sleep = "import time; time.sleep(60)"
        process = await asyncio.create_subprocess_exec(sys.executable, "-c", sleep, cwd=root)

        async def poll():
            return "", "", process.returncode

        async def close():
            if process.returncode is None:
                process.terminate()
            await process.wait()

        return SimpleNamespace(proc=process, poll=poll, interrupt=close, close=close)

    transport = httpx.ASGITransport(app=observer.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:

        async def running(user_id, token=TOKEN):
            result = await client.post(
                "/workbench-test/process-observations",
                headers={"Authorization": "Bearer " + token},
                json={"user_id": user_id},
            )
            if result.status_code != 200:
                return result.status_code
            assert result.json()["complete"] is True
            return result.json()["appOwnerRunningWorkers"]

        assert await running("observer-user") == 0
        owner = ("workbench-19-isolated-owner", "observer-user")
        try:
            value = await server.process_sessions.start(start, owner, yield_time_ms=0)
            entry = server.process_sessions.entries[value["session_id"]]
            entry.stdout = "retained-output"
            assert await running("observer-user") == 1
            assert entry.stdout == "retained-output"
            assert await running("other") == 0
            assert await running("observer-user", "wrong-token") == 401
        finally:
            await server.process_sessions.close_owner(owner[0])
        assert await running("observer-user") == 0

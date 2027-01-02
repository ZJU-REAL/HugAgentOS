"""The injected job SDK with recorded callbacks, and readers for those calls."""

import pytest
from core.jobs.execution.sdk import SDK_SOURCE


def _updates(ns):
    return [p for path, p in ns["_calls"] if path == "ledger" and p.get("op") == "update"]


def _logs(ns):
    return [str(p.get("message") or "") for path, p in ns["_calls"] if path == "log"]


@pytest.fixture()
def sdk():
    """The SDK source that is really injected into the sandbox, with its callback recorded."""
    ns: dict = {}
    exec(compile(SDK_SOURCE, "<sdk>", "exec"), ns)
    calls: list = []

    def fake_post(path, payload, timeout=180):
        calls.append((path, payload))
        if payload.get("op") == "pending":
            return []
        if path == "ledger" and payload.get("op") == "seed":
            return {"created": len(payload.get("items") or []), "skipped": 0}
        return {"ok": True, "known_key": True}

    ns["_post"] = fake_post
    ns["_calls"] = calls
    return ns

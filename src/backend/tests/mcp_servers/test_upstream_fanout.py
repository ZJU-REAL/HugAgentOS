"""Upstream requests that do not depend on each other, and lookups that need one query, not one per row."""

import threading
from types import SimpleNamespace

import pytest


def test_the_titles_of_all_knowledge_bases_come_from_one_query(db_session):
    from datetime import timedelta

    from core.foundation.infra.time import utc_now
    from extensions.mcp_servers.retrieve_dataset_content_mcp.impl import (
        _TITLES_PER_KB,
        _latest_titles,
    )
    from features.knowledge.models import KBDocument
    from sqlalchemy import inspect

    now = utc_now()
    required = {
        column.key: "x"
        for column in inspect(KBDocument).columns
        if not column.nullable
        and column.default is None
        and column.server_default is None
        and column.type.python_type is str
    }
    for kb, count in (("a", _TITLES_PER_KB + 2), ("b", 1)):
        for n in range(count):
            db_session.add(
                KBDocument(
                    **{
                        **required,
                        "document_id": f"{kb}{n}",
                        "kb_id": kb,
                        "title": f"{kb}{n}",
                        "size_bytes": 1,
                        "uploaded_at": now - timedelta(hours=n),
                    }
                )
            )
    db_session.add(
        KBDocument(
            **{
                **required,
                "document_id": "gone",
                "kb_id": "b",
                "title": "gone",
                "size_bytes": 1,
                "uploaded_at": now,
                "deleted_at": now,
            }
        )
    )
    db_session.commit()
    titles = _latest_titles(db_session, ["a", "b", "empty"])
    assert titles == {"a": [f"a{n}" for n in range(_TITLES_PER_KB)], "b": ["b0"]}


async def test_the_browser_tool_names_its_refusal_to_the_model(monkeypatch):
    import httpx
    from extensions.mcp_servers.browser_runtime_mcp import server
    from mcp.server.mcpserver.exceptions import ToolError

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda request: httpx.Response(409, json={"detail": "browser_control_held_by_user"})
    )
    monkeypatch.setattr(server.httpx, "AsyncClient", lambda **kw: real_client(transport=transport))
    monkeypatch.setattr("core.capabilities.mcp.invocation.verify", lambda headers, audience: {})
    headers = {server.HDR_USER: "u", server.HDR_CHAT: "c"}
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(headers=headers)))
    # The SDK passes only a ToolError's message on; anything else reads "Error executing tool".
    with pytest.raises(ToolError, match="browser_control_held_by_user"):
        await server.browser_close(ctx, "r")


def test_a_crashed_mcp_child_waits_without_holding_up_the_others(monkeypatch):
    """The launcher's supervision loop on a clock of its own."""
    from extensions.mcp_servers import _launcher as launcher

    clock, started, stop = [0.0], [], []

    class Shutdown(threading.Event):
        def __init__(self):
            super().__init__()
            stop.append(self)

    def start(self):
        started.append((self.server_id, clock[0]))
        self.started_at = clock[0]
        # "bad" dies at once, "late" only at 20 s, right while "bad" waits for its longer backoffs.
        dies = (
            clock[0] + 0.1 if self.server_id == "bad" else 20.0 if clock[0] == 0 else float("inf")
        )
        self.proc = SimpleNamespace(poll=lambda: 1 if clock[0] >= dies else None, pid=1)

    def sleep(seconds):
        clock[0] += seconds
        if clock[0] > 35:
            stop[0].set()

    monkeypatch.setattr(launcher, "PORTS", {"bad": 1, "late": 2})
    monkeypatch.setattr(launcher._Child, "start", start)
    monkeypatch.setattr(launcher, "_terminate_all", lambda children: None)
    monkeypatch.setattr(launcher.signal, "signal", lambda *args: None)
    monkeypatch.setattr(launcher, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(
        launcher, "threading", SimpleNamespace(Event=Shutdown, Thread=threading.Thread)
    )
    assert launcher.main() == 0
    again = [at for name, at in started if name == "late"][1]
    assert again <= 20 + 1 + 2 * launcher._POLL_INTERVAL
    bad = [at for name, at in started if name == "bad"]
    assert [b - a for a, b in zip(bad, bad[1:])] == sorted(
        b - a for a, b in zip(bad, bad[1:])
    ) and len(bad) >= 4
    # A child that ran for a whole crash window starts over with a short backoff.
    child = launcher._Child("x", 1)
    child.backoff, child.started_at, clock[0] = 16.0, 0.0, launcher._CRASH_WINDOW + 1
    child.settle()
    assert child.backoff == launcher._BACKOFF_INITIAL

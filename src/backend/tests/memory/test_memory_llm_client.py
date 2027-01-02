"""The memory model's client: one per event loop, released when a short-lived loop ends."""

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import core.memory.llm as memory_base
import pytest
from core.evolution.cycle.candidates.records import run_async
from core.memory.profile import service as profile
from core.models.completions.endpoint import Endpoint

_REPLY = b'{"choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}]}'


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive, so a client holds on to its connection

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(_REPLY)))
        self.end_headers()
        self.wfile.write(_REPLY)

    def log_message(self, *args):
        pass


@pytest.fixture
def model(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoint = Endpoint(
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        api_key="k",
        model_name="m",
        thinking_off="not_thinking",
    )
    monkeypatch.setattr(memory_base, "_STATE", memory_base.BaseState())
    monkeypatch.setattr(memory_base, "resolve_memory_model", lambda: (endpoint, {}))
    yield
    server.shutdown()
    server.server_close()


def _ask():
    return memory_base.run_llm_with_prompt("p", timeout_s=5)


async def test_extraction_still_works_after_an_evolution_cycle_used_the_model(model):
    assert await _ask() == "ok"
    assert await asyncio.to_thread(lambda: run_async(_ask())) == "ok"
    assert await _ask() == "ok"
    assert len(memory_base.process_state().clients) == 1


async def test_one_loop_reuses_its_client(model):
    await _ask()
    (held,) = memory_base.process_state().clients.values()
    await _ask()
    assert list(memory_base.process_state().clients.values()) == [held]


async def test_profile_compaction_uses_the_shared_client_and_leaves_room_to_think(monkeypatch):
    requests = []

    async def create(**kwargs):
        requests.append(kwargs)
        message = SimpleNamespace(content="", reasoning_content="让我想想怎么压缩……")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    async def get_client(_wait_s):
        return client, "m", memory_base._Thinking(thinks=None, field=None)

    monkeypatch.setattr(memory_base, "_get_client", get_client)
    # Thinking is not the compacted profile, whatever an extractor may find in it.
    assert await profile._run_compact_llm("- **identity.name**: 小明", 400) == ""
    assert requests[0]["max_tokens"] > 400

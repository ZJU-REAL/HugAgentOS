"""Run the production agent factory in a fresh process, against a scripted model endpoint."""

import json
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def run_isolated(tmp_path, scenario, **env) -> None:
    """Run ``scenario`` (a module-level function) in its own process and database.

    A separate process keeps cached model settings away from the developer's database.
    """
    settings = {
        "DATABASE_URL": f"sqlite:///{tmp_path / 'factory.db'}",
        "REDIS_URL": "",
        "JX_CAPABILITIES_ENABLED": "false",
        "CODE_CAPABILITY_ENABLED": "false",
        "SANDBOX_TOOLS_ENABLED": "false",
        "LOCAL_MODE": "false",
        "NO_PROXY": "127.0.0.1,localhost",
        **dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"), ""),
        **env,
    }
    proxies = {key.lower(): value for key, value in settings.items() if key.endswith("PROXY")}
    code = (
        "from tests.llm.factory_test_support import prepare_product; prepare_product()\n"
        f"from {scenario.__module__} import {scenario.__name__} as scenario; scenario()"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, **settings, **proxies},
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-8000:]


def prepare_product() -> None:
    from core.foundation.db.engine import Base, engine
    from core.foundation.harness.registry import load_models
    from features import (
        register_model_credentials,
        register_product_tools,
        register_run_capabilities,
    )
    from features.installed import INSTALLED_FEATURES

    register_product_tools()
    register_run_capabilities()
    register_model_credentials()
    load_models(INSTALLED_FEATURES)
    Base.metadata.create_all(engine)


def add_model(db, name: str, url: str = "http://127.0.0.1:1") -> str:
    from core.models.repository import create_provider

    return create_provider(
        db,
        display_name=name,
        provider_type="chat",
        base_url=url + "/v1",
        api_key="test-only",
        model_name=name,
        extra_config={
            "context_length": 32768,
            "api_protocol": "chat_completions",
            "thinking_off": "chat_template_kwargs",
        },
    ).provider_id


def add_main_model(db, name: str = "main", url: str = "http://127.0.0.1:1") -> str:
    from core.models.repository import assign_role

    provider_id = add_model(db, name, url)
    assign_role(db, "main_agent", provider_id)
    return provider_id


@contextmanager
def model_server(*deltas, unavailable: tuple[str, ...] = ()):
    """An OpenAI-style endpoint streaming ``deltas`` in turn, the last one repeatedly.

    Yields its URL and the requests it received; ``unavailable`` models answer 503.
    """
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(payload)
            status, body = 503, b""
            if payload["model"] not in unavailable:
                delta = deltas[min(len(requests), len(deltas)) - 1]
                status, body = 200, self.stream(payload["model"], delta)
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        @staticmethod
        def stream(model, delta) -> bytes:
            finish = "tool_calls" if "tool_calls" in delta else "stop"
            head = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": model}
            choices = [
                {"index": 0, "delta": {"role": "assistant", **delta}, "finish_reason": None},
                {"index": 0, "delta": {}, "finish_reason": finish},
            ]
            events = [json.dumps({**head, "choices": [choice]}) for choice in choices]
            return "".join(f"data: {event}\n\n" for event in [*events, "[DONE]"]).encode()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

"""The Redis password: required by compose, sent verbatim, never logged."""

import asyncio
import socket
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
from weakref import WeakKeyDictionary

import core.foundation.infra.redis as redis_module
import pytest
import redis
import yaml
from personal_agent.memory.dreaming import wake
from tests.redis_support import redis_server_binary

ROOT = Path(__file__).resolve().parents[3]
PASSWORD = "p@ss:/w?rd#%41 $x\"'"


def _configure(monkeypatch, url, password=""):
    settings = SimpleNamespace(redis=SimpleNamespace(url=url, password=password, socket_timeout=30))
    monkeypatch.setattr(redis_module, "settings", settings)
    monkeypatch.setattr(redis_module, "_redis_pools", WeakKeyDictionary())


@pytest.fixture(scope="module")
def redis_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen(
        [redis_server_binary(), "--port", str(port), "--save", "", "--requirepass", PASSWORD],
        stdout=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.05)
        yield port
    finally:
        server.terminate()
        server.wait(10)


@pytest.mark.parametrize(
    "url, password",
    [
        ("redis://127.0.0.1:{port}/0", PASSWORD),
        ("redis://:" + quote(PASSWORD, safe="") + "@127.0.0.1:{port}/0", "another password"),
    ],
)
def test_clients_authenticate_with_special_characters(monkeypatch, redis_port, url, password):
    _configure(monkeypatch, url.format(port=redis_port), password)

    async def ping():
        assert await redis_module.get_redis().ping()
        await redis_module.close_redis()

    asyncio.run(ping())
    with redis_module.create_sync_client() as client:
        assert client.ping()
        client.delete(wake.KEY)
        monkeypatch.setattr(wake, "redis_configured", lambda: True)
        wake.notify()
        assert client.llen(wake.KEY) == 1


def test_missing_password_is_refused(monkeypatch, redis_port):
    _configure(monkeypatch, f"redis://127.0.0.1:{redis_port}/0")
    with redis_module.create_sync_client() as client, pytest.raises(redis.AuthenticationError):
        client.ping()


@pytest.mark.parametrize(
    "url",
    [
        "redis://redis:6379/0",
        "redis://user:hunter2@redis:6379/0",
        "redis://redis:6379/0?password=hunter2",
        "redis://redis:6379/0?password=hun@hunter2",
    ],
)
def test_pool_creation_does_not_log_the_password(monkeypatch, url):
    _configure(monkeypatch, url, "hunter2")
    logged = []
    monkeypatch.setattr(
        redis_module, "logger", SimpleNamespace(info=lambda *a, **kw: logged.append((a, kw)))
    )

    async def create():
        redis_module.get_redis()

    asyncio.run(create())
    assert "redis:6379/0" in logged[0][1]["url"]
    assert "hunter2" not in repr(logged)


def test_compose_requires_the_password_and_publishes_internal_ports_on_loopback():
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    server = services["redis"]["command"]
    assert server[server.index("--requirepass") + 1].startswith("${REDIS_PASSWORD:?")
    for name in ("backend", "mcp"):
        assert services[name]["environment"]["REDIS_PASSWORD"].startswith("${REDIS_PASSWORD:?")
    published = {
        name: service["ports"] for name, service in services.items() if service.get("ports")
    }
    assert published.pop("frontend") == ["${FRONTEND_PORT:-3002}:80"]
    assert {"postgres", "redis", "backend"} <= published.keys()
    for name, ports in published.items():
        for port in ports:
            assert port.startswith("${INTERNAL_BIND_IP:-127.0.0.1}:"), (name, port)

"""A plugin manifest may name only the runtime settings the host offers to plugins."""

from __future__ import annotations

import json

import pytest

from core.capabilities.plugins.resources import crypto
from core.capabilities.plugins.resources.configuration import PLUGIN_READABLE_ENV, runtime_configuration
from extensions.paths import PLUGINS_DIR


def _resource(env, **spec):
    return {"configuration": {"value": {"env": env, "type": "string", "default": "declared", **spec}}}


@pytest.mark.parametrize(
    "env",
    ["DATABASE_URL", "REDIS_URL", "AWS_ACCESS_KEY_ID", "HTTPS_PROXY", "HUGAGENT_HOME", "CONFIG_TOKEN"],
)
def test_manifest_cannot_read_host_environment(monkeypatch, env):
    monkeypatch.setenv(env, "postgresql://admin:pass@db/prod")
    assert runtime_configuration(_resource(env)) == {"value": "declared"}


def test_offered_setting_reaches_the_worker(monkeypatch):
    monkeypatch.setenv("HUGAGENT_BROWSER_CDP_ENDPOINT", "ws://127.0.0.1:1/x")
    assert runtime_configuration(_resource("HUGAGENT_BROWSER_CDP_ENDPOINT")) == {"value": "ws://127.0.0.1:1/x"}


def test_every_shipped_manifest_setting_is_offered():
    declared = set()
    for path in PLUGINS_DIR.glob("*/*/plugin.json"):
        ui = json.loads(path.read_text(encoding="utf-8")).get("extensions", {}).get("org.hugagent", {}).get("ui") or {}
        for module in (ui.get("contributes") or {}).get("modules") or []:
            for spec in ((module.get("resource") or {}).get("configuration") or {}).values():
                declared.add(spec["env"])
    assert declared and declared <= PLUGIN_READABLE_ENV


@pytest.fixture
def local_key(tmp_path, monkeypatch):
    monkeypatch.delenv("PLUGIN_RESOURCE_SECRET_KEY", raising=False)
    monkeypatch.delenv("EMAIL_SECRET_KEY", raising=False)
    monkeypatch.setenv("HUGAGENT_HOME", str(tmp_path))
    monkeypatch.setattr("core.config.local_mode.local_mode_enabled", lambda: True)
    return tmp_path / ".plugin-resource-key"


def test_key_file_left_empty_by_an_interrupted_start_is_completed(local_key):
    local_key.touch(mode=0o600)
    assert crypto.decrypt_secret(crypto.encrypt_secret("state")) == "state"
    assert local_key.stat().st_mode & 0o077 == 0


def test_existing_key_is_never_replaced(local_key):
    sealed = crypto.encrypt_secret("state")
    before = local_key.read_bytes()
    assert crypto.decrypt_secret(sealed) == "state"
    assert local_key.read_bytes() == before


def test_concurrent_first_use_agrees_on_one_key(local_key):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(8) as pool:
        sealed = list(pool.map(lambda n: crypto.encrypt_secret(str(n)), range(32)))
    assert [crypto.decrypt_secret(value) for value in sealed] == [str(n) for n in range(32)]

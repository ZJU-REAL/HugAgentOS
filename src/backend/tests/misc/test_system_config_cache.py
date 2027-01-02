"""The config cache reloads ahead of expiry, off the caller's thread."""

import threading

import pytest
from core.foundation.config.store import system_config
from core.foundation.config.store.system_config import SystemConfigService


class _Store:
    def __init__(self):
        self.value, self.threads = "one", []
        self.loaded = threading.Event()

    def load(self):
        self.threads.append(threading.get_ident())
        result = {"k": self.value}, {"k": {"group_key": "g"}}
        self.loaded.set()
        return result


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(system_config.time, "monotonic", lambda: now[0])
    return now


@pytest.fixture
def store(monkeypatch):
    fake = _Store()
    monkeypatch.setattr(system_config, "system_configuration_store", lambda: fake)
    return fake


def _wait_idle(service):
    for thread in threading.enumerate():
        if thread.name == "system-config-refresh":
            thread.join(5)
    assert service._refreshing is False


def test_a_read_past_half_life_is_served_at_once_and_refreshed_behind(clock, store):
    service = SystemConfigService()
    assert service.get("k") == "one"
    store.value = "two"
    clock[0] += system_config.CACHE_TTL_SECONDS / 2 + 1
    service.get("k")
    _wait_idle(service)
    assert service.get("k") == "two"
    assert store.threads[0] == threading.get_ident() != store.threads[1]


def test_an_expired_cache_is_never_served(clock, store):
    service = SystemConfigService()
    service.get("k")
    store.value = "two"
    clock[0] += system_config.CACHE_TTL_SECONDS + 1
    assert service.get("k") == "two"


def test_invalidation_is_visible_to_the_next_read(clock, store):
    service = SystemConfigService()
    service.get("k")
    store.value = "two"
    service.invalidate_cache()
    assert service.get("k") == "two"


def test_a_reader_survives_an_invalidation_between_lookup_and_use(clock, store):
    """``invalidate_cache`` used to empty the very dict a concurrent ``get`` was reading."""
    service = SystemConfigService()
    service.get("k")
    held = service._cache
    service.invalidate_cache()
    assert held == {"k": "one"}

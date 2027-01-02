"""Shared fixtures for memory subsystem tests."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.memory.vector import client as memory_backend
from core.memory.writing import pipeline as P
from core.memory.outbox import common as outbox_common
from core.memory.outbox import worker as outbox_worker
from tests.memory.outbox_test_support import _configure_db, _memory_settings, close_milvus_breaker


@pytest.fixture
def patch_memory_settings(monkeypatch):
    """Patch ``settings.memory`` on one or more modules with shared defaults."""

    def _patch(*modules, **overrides):
        cfg = SimpleNamespace(memory=_memory_settings(**overrides))
        for mod in modules or (outbox_common, P, memory_backend):
            monkeypatch.setattr(mod, "settings", cfg)
        return cfg.memory

    return _patch


@pytest.fixture
def outbox_env(db_session, monkeypatch, patch_memory_settings):
    """Configure an isolated outbox DB + settings (+ optional semaphore/breaker reset)."""

    def _setup(*, backend: bool = False, reset_semaphore: bool = True, closed_breaker: bool = False, **overrides):
        factory = _configure_db(db_session, monkeypatch)
        targets = (outbox_common, P, memory_backend) if backend else (outbox_common, P)
        patch_memory_settings(*targets, **overrides)
        if reset_semaphore:
            outbox_worker.process_state().job_slots = None
        if closed_breaker:
            close_milvus_breaker(monkeypatch)
        return factory

    return _setup

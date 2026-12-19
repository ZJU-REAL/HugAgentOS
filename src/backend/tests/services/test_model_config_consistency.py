"""Committed model changes must be visible to independently cached workers."""

import os
import subprocess
import sys
import threading

from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

import core.db.models  # noqa: F401
from core.db import config_revision
from core.db.constants import MODEL_CONFIG_REVISION_KEY
from core.db.engine import Base
from core.db.models import ModelProvider
from core.models import config as model_config
from core.models.config import ModelConfigService
from core.models.repository import assign_role, create_provider, unassign_role, update_provider


def _bind_session(db_session, monkeypatch):
    monkeypatch.setattr(model_config, "SessionLocal", sessionmaker(bind=db_session.get_bind()))


def _add_provider(db, name: str, *, role: str | None = None, model_name: str | None = None, **kwargs):
    provider = create_provider(
        db,
        display_name=name,
        provider_type="chat",
        base_url="http://example.invalid",
        api_key="test",
        model_name=name if model_name is None else model_name,
        **kwargs,
    )
    if role is not None:
        assign_role(db, role, provider.provider_id)
    return provider


def _track_revision_reads(monkeypatch) -> list[str]:
    reads: list[str] = []
    real_read = config_revision.read_revision
    monkeypatch.setattr(
        config_revision,
        "read_revision",
        lambda db, key: reads.append(key) or real_read(db, key),
    )
    return reads


def test_independent_workers_observe_committed_role_and_provider_changes(db_session, monkeypatch):
    _bind_session(db_session, monkeypatch)
    provider = _add_provider(
        db_session, "old", role="subagent", extra_config={"context_length": 8192}
    )
    workers = [ModelConfigService(), ModelConfigService()]
    for worker in workers:
        assert worker.resolve("subagent").model_name == "old"
        assert worker.resolve_provider(provider.provider_id).model_name == "old"
    update_provider(db_session, provider.provider_id, model_name="new")
    for worker in workers:
        assert worker.resolve("subagent").model_name == "new"
        assert worker.resolve_provider(provider.provider_id).model_name == "new"
    unassign_role(db_session, "subagent")
    for worker in workers:
        assert worker.resolve("subagent") is None
    update_provider(db_session, provider.provider_id, is_active=False)
    for worker in workers:
        assert worker.resolve_provider(provider.provider_id) is None
        assert worker.resolve_failover_chain(None) == []


def test_separate_process_observes_commit_without_restart(tmp_path):
    url = f"sqlite:///{tmp_path / 'workers.db'}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as db:
        provider = _add_provider(db, "old", role="subagent")
        # Another process's commit is seen once its revision check is due
        # (at most _CHECK_INTERVAL_S later), without a restart.
        script = """
import sys, time
from core.models.config import ModelConfigService
service = ModelConfigService()
def name():
    cfg = service.resolve('subagent')
    return cfg.model_name if cfg else None
def changed(previous):
    deadline = time.monotonic() + 5
    while name() == previous and time.monotonic() < deadline:
        time.sleep(0.05)
    return name()
print(name(), flush=True)
sys.stdin.readline()
print(changed('old'), flush=True)
sys.stdin.readline()
print(changed('new'), flush=True)
"""
        child = subprocess.Popen(
            [sys.executable, "-c", script],
            env=dict(os.environ, DATABASE_URL=url),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert child.stdout.readline().strip() == "old"
            update_provider(db, provider.provider_id, model_name="new")
            child.stdin.write("next\n")
            child.stdin.flush()
            assert child.stdout.readline().strip() == "new"
            unassign_role(db, "subagent")
            child.stdin.write("next\n")
            child.stdin.flush()
            assert child.stdout.readline().strip() == "None"
            assert child.wait(timeout=10) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    engine.dispose()


def test_current_snapshot_is_served_while_another_thread_reloads(db_session, monkeypatch):
    _bind_session(db_session, monkeypatch)
    _add_provider(db_session, "main", role="main_agent")
    service = ModelConfigService()
    assert service.resolve("main_agent").model_name == "main"

    # A reload in progress elsewhere must not hold up lookups whose revision matches.
    with service._refresh_lock:
        result = []
        reader = threading.Thread(target=lambda: result.append(service.resolve("main_agent")))
        reader.start()
        reader.join(timeout=5)
        assert not reader.is_alive()
    assert result[0].model_name == "main"


def test_context_length_falls_back_to_unassigned_providers(db_session, monkeypatch):
    _bind_session(db_session, monkeypatch)
    _add_provider(db_session, "spare", extra_config={"context_length": 32768})
    service = ModelConfigService()
    assert service.get_context_length_by_model_name("spare") == 32768
    assert service.get_context_length_by_model_name("missing") is None


def test_revision_read_is_throttled_but_changes_still_take_effect(db_session, monkeypatch):
    """One revision read per interval; this process's commits are seen at once."""
    _bind_session(db_session, monkeypatch)
    reads = _track_revision_reads(monkeypatch)
    provider = _add_provider(db_session, "main", role="main_agent", model_name="v1")
    service = ModelConfigService()
    monkeypatch.setattr(model_config, "_CHECK_INTERVAL_S", 3600.0)
    assert service.resolve("main_agent").model_name == "v1"
    reads.clear()

    # A burst of lookups (one agent assembly) reads the revision at most once.
    for _ in range(20):
        service.resolve("main_agent")
        service.resolve_provider(provider.provider_id)
        service.resolve_failover_chain(None)
    assert reads == []

    # A commit in this process is visible on the very next lookup.
    update_provider(db_session, provider.provider_id, model_name="v2")
    assert service.resolve("main_agent").model_name == "v2"

    # Another process commits through its own connection: no session event
    # here, so this worker keeps its snapshot until the revision check is due.
    with db_session.get_bind().begin() as connection:
        connection.execute(
            update(ModelProvider)
            .where(ModelProvider.provider_id == provider.provider_id)
            .values(model_name="v3")
        )
        config_revision.bump_revision(connection, MODEL_CONFIG_REVISION_KEY, "other-worker")
    assert service.resolve("main_agent").model_name == "v2"
    monkeypatch.setattr(model_config, "_CHECK_INTERVAL_S", 0.0)
    assert service.resolve("main_agent").model_name == "v3"

    # Rows written without a revision bump are reloaded once invalidated.
    monkeypatch.setattr(model_config, "_CHECK_INTERVAL_S", 3600.0)
    with db_session.get_bind().begin() as connection:
        connection.execute(
            update(ModelProvider)
            .where(ModelProvider.provider_id == provider.provider_id)
            .values(model_name="v4")
        )
    service.invalidate_cache()
    assert service.resolve("main_agent").model_name == "v4"


def test_ensure_current_checks_the_revision_for_the_lookups_that_follow(db_session, monkeypatch):
    _bind_session(db_session, monkeypatch)
    _add_provider(db_session, "main", role="main_agent")
    service = ModelConfigService()
    service.ensure_current()
    reads = _track_revision_reads(monkeypatch)
    assert service.resolve("main_agent").model_name == "main"
    assert service.get_context_length_by_model_name("main") is None
    assert reads == []

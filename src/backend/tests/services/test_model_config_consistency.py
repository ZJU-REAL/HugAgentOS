"""Committed model changes must be visible to independently cached workers."""


from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

import core.foundation.db.models  # noqa: F401
from core.foundation.db.revisions import config_revision
from core.foundation.db.constants import MODEL_CONFIG_REVISION_KEY
from core.foundation.db.models import ModelProvider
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

"""Test-wide defaults for the evolution suite.

Readiness probes a live embedding endpoint. A unit suite that makes network
calls is slow, order-dependent and fails wherever the network is absent — this
one already produced a test that passed alone and failed in the suite. The probe
is therefore stubbed by default; the tests that are *about* readiness override
it explicitly.
"""

import pytest

from core.evolution.cycle import readiness as R


@pytest.fixture(autouse=True)
def ready_by_default(request, monkeypatch):
    # Tests that are *about* the probe itself opt out, otherwise they would be
    # asserting against the stub rather than against the code.
    if request.node.get_closest_marker("real_readiness"):
        R.reset_cache()
        yield
        R.reset_cache()
        return
    monkeypatch.setattr(
        R,
        "check_readiness",
        lambda **_kw: R.Readiness(
            ready=True,
            requirements=[
                R.Requirement(R.REQUIREMENT_EMBEDDING, "向量模型（embedding）", True, "stub"),
                R.Requirement(R.REQUIREMENT_GENERATOR, "生成模型", True, "stub"),
            ],
        ),
    )
    R.reset_cache()
    yield
    R.reset_cache()


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_readiness: exercise the real readiness probe instead of the stub",
    )


_EVOLUTION_DB_PATCH_MODULES = (
    "core.evolution.cycle.activation",
    "core.evolution.cycle.episode_views",
    "core.evolution.cycle.candidate_records",
    "core.evolution.cycle.skill_release",
    "core.evolution.cycle.profile_release",
    "core.evolution.cycle.cycle_extras",
    "core.evolution.generators.memory_apply",
    "core.evolution.profiles.agent_profile",
    "core.evolution.profiles.profile_selection",
    "core.evolution.profiles.user_settings",
    "core.evolution.profiles.personal_review",
    "core.evolution.profiles.personal",
)


@pytest.fixture
def evolution_db(monkeypatch):
    """In-memory SQLite with all evolution tables wired into every evolution SessionLocal."""
    import importlib
    import core.memory.weights as weights_mod
    from core.db.models import AdminSkill, ContentBlock
    from core.db.models.evolution import (
        EvolutionAgentProfile,
        EvolutionCandidate,
        EvolutionCreditDecision,
        EvolutionEpisode,
        EvolutionEvidencePack,
        EvolutionMemoryOp,
        EvolutionPromotionLink,
        EvolutionRelease,
        EvolutionTraceEvent,
    )
    from tests.db_support import memory_engine, session_factory, share_factory

    tables = [
        EvolutionEpisode.__table__,
        EvolutionTraceEvent.__table__,
        EvolutionCandidate.__table__,
        EvolutionRelease.__table__,
        EvolutionAgentProfile.__table__,
        EvolutionMemoryOp.__table__,
        EvolutionEvidencePack.__table__,
        EvolutionCreditDecision.__table__,
        EvolutionPromotionLink.__table__,
        AdminSkill.__table__,
        ContentBlock.__table__,
    ]
    engine = memory_engine(tables=tables)
    factory = session_factory(engine)
    share_factory(monkeypatch, factory)
    for mod_name in _EVOLUTION_DB_PATCH_MODULES:
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        if hasattr(mod, "SessionLocal"):
            monkeypatch.setattr(mod, "SessionLocal", factory)
    monkeypatch.setattr(weights_mod.process_state(), "cache", {})
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def db(evolution_db):
    return evolution_db

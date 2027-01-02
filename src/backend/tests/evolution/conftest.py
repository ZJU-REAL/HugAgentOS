"""Shared fixtures of the evolution suite: a stubbed readiness probe and a wired database."""

import pytest

from core.evolution.cycle import loop, personal
from core.evolution.cycle import readiness as R


@pytest.fixture(autouse=True)
def ready_by_default(request, monkeypatch):
    """The real probe calls a live embedding endpoint; only tests about it opt out."""
    if not request.node.get_closest_marker("real_readiness"):
        ready = R.Readiness(
            ready=True,
            requirements=[
                R.Requirement(R.REQUIREMENT_EMBEDDING, "向量模型（embedding）", True, "stub"),
                R.Requirement(R.REQUIREMENT_GENERATOR, "生成模型", True, "stub"),
            ],
        )
        for module in (R, loop, personal):
            monkeypatch.setattr(module, "check_readiness", lambda: ready)
    R.process_state().cached = None
    yield
    R.process_state().cached = None


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_readiness: exercise the real readiness probe instead of the stub",
    )


# Modules that hold their own reference to ``SessionLocal``.
_SESSION_OWNERS = (
    "core.evolution.backfill",
    "core.evolution.release.activation",
    "core.evolution.cycle.candidates.records",
    "core.evolution.cycle.episode_views",
    "core.evolution.release.profile_release",
    "core.evolution.release.skill_release",
    "core.evolution.cycle.trigger",
    "core.evolution.release.undo",
    "core.evolution.evidence.trace_assembler",
    "core.evolution.evidence.events",
    "core.evolution.cycle.personal",
    "core.evolution.release.personal_review",
    "core.evolution.prefs",
    "core.evolution.settlement.settlement_store",
)


@pytest.fixture
def db_factory(monkeypatch):
    """Session factory over an in-memory SQLite that every evolution module opens."""
    import core.foundation.db.models as models
    import core.foundation.db.models.evolution as evolution_models
    from core.foundation.db.revisions import capability_revision
    from core.evolution.profiles import profile_selection
    from core.memory.recall import weights
    from tests.db_support import memory_engine, patch_session_local, session_factory

    tables = [
        getattr(evolution_models, name).__table__
        for name in (
            "EvolutionEpisode",
            "EvolutionTraceEvent",
            "EvolutionCandidate",
            "EvolutionRelease",
            "EvolutionAgentProfile",
            "EvolutionMemoryOp",
            "EvolutionEvidencePack",
            "EvolutionCreditDecision",
            "EvolutionPromotionLink",
        )
    ]
    tables += [
        models.AdminSkill.__table__,
        models.AdminSkillVersion.__table__,
        models.ChatMessage.__table__,
        models.ChatSession.__table__,
        models.SystemConfig.__table__,
        models.ToolCallLog.__table__,
        models.UserAgent.__table__,
        models.UserShadow.__table__,
        # Skill and profile writes move the capability revision kept here.
        models.ContentBlock.__table__,
    ]
    engine = memory_engine(tables=tables)
    factory = patch_session_local(monkeypatch, session_factory(engine), *_SESSION_OWNERS)
    monkeypatch.setattr(weights.process_state(), "cache", {})
    monkeypatch.setattr(profile_selection, "_ACTIVE", capability_revision.RevisionMemo())
    capability_revision._expire_observed()
    yield factory
    engine.dispose()


@pytest.fixture
def db(db_factory):
    with db_factory() as session:
        yield session

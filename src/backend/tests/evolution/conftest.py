"""Shared fixtures of the evolution suite: a stubbed readiness probe and a wired database."""

import pytest

from core.evolution.cycle import readiness as R


@pytest.fixture(autouse=True)
def ready_by_default(request, monkeypatch):
    """The real probe calls a live embedding endpoint; only tests about it opt out."""
    if not request.node.get_closest_marker("real_readiness"):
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


# Modules that hold their own reference to ``SessionLocal``.
_SESSION_OWNERS = (
    "core.evolution.backfill",
    "core.evolution.cycle.activation",
    "core.evolution.cycle.candidate_records",
    "core.evolution.cycle.episode_views",
    "core.evolution.cycle.profile_release",
    "core.evolution.cycle.skill_release",
    "core.evolution.cycle.trigger",
    "core.evolution.cycle.undo",
    "core.evolution.evidence.trace_assembler",
    "core.evolution.evidence.trace_store",
    "core.evolution.profiles.personal",
    "core.evolution.profiles.personal_review",
    "core.evolution.profiles.prefs",
    "core.evolution.profiles.user_settings",
    "core.evolution.settlement.settlement_store",
)


@pytest.fixture
def db_factory(monkeypatch):
    """Session factory over an in-memory SQLite that every evolution module opens."""
    import core.db.models as models
    import core.db.models.evolution as evolution_models
    from core.db import capability_revision
    from core.evolution.profiles import profile_selection
    from core.memory import weights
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

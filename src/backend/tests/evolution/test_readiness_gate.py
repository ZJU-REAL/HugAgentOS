"""Evolution refuses to run without the dependencies it needs, and says which one."""

import pytest

from core.evolution.cycle import loop as loop_module
from core.evolution.cycle import readiness as R
from core.evolution.cycle import personal as PE
from core.models.retrieval import embedding as vector_embedding


@pytest.mark.parametrize(
    "run_cycle",
    [lambda: loop_module.run_evolution_cycle(limit=10), lambda: PE.run_personal_cycle("u1")],
    ids=["fleet", "personal"],
)
def test_a_cycle_refuses_rather_than_running_degraded(monkeypatch, run_cycle):
    not_ready = R.Readiness(
        ready=False,
        requirements=[
            R.Requirement(R.REQUIREMENT_EMBEDDING, "向量模型（embedding）", False, "down"),
            R.Requirement(R.REQUIREMENT_GENERATOR, "生成模型", True, "ok"),
        ],
    )
    for module in (loop_module, PE):
        monkeypatch.setattr(module, "check_readiness", lambda: not_ready)
    report = run_cycle()
    assert (report["skipped"], report["candidates"]) == ("not_ready", [])
    assert report["readiness"]["blocking"] == ["embedding"]


def _refused(*_args, **_kwargs):
    raise RuntimeError("connection refused")


@pytest.mark.parametrize("embed", [_refused, lambda *_a, **_kw: []], ids=["down", "empty_vector"])
def test_a_configured_embedding_service_must_actually_answer(monkeypatch, embed):
    monkeypatch.setattr(vector_embedding, "embed_text", embed)
    requirement = R._check_embedding()
    assert requirement.ok is False and requirement.impact


@pytest.mark.real_readiness
def test_the_probe_is_cached_until_reset(monkeypatch):
    """Each probe costs a real request; a configuration fix must not wait for the TTL."""
    calls = []

    def probe():
        calls.append(1)
        return R.Requirement(R.REQUIREMENT_EMBEDDING, "向量模型", True, "ok")

    monkeypatch.setattr(R, "_check_embedding", probe)
    monkeypatch.setattr(
        R, "_check_generator", lambda: R.Requirement(R.REQUIREMENT_GENERATOR, "生成", True)
    )
    R.check_readiness()
    R.check_readiness()
    assert len(calls) == 1
    R.process_state().cached = None
    R.check_readiness()
    assert len(calls) == 2

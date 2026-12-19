"""A run's model is resolved by one owner: assembly and BEFORE_RUN agree, roles are kept.

Drives the real factory phase, the real BEFORE_RUN hook and the real model cache; only the
configuration service and the model constructors are fakes, so the test sees which model a
request would actually be sent to.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from core.harness.hooks import HookStage, Invocation
from core.llm.factory.request import AgentRequest
from core.llm.factory.runtime import model_selection as factory_selection
from core.llm.runtime import model_cache
from core.llm.runtime.model_selection_adapter import apply_model_selection, model_selection_input
from core.models import chat_models, failover
from core.models.config import ResolvedModelConfig
from core.models.selection_hook import select_model


def _cfg(provider_id: str, model_name: str) -> ResolvedModelConfig:
    return ResolvedModelConfig(
        provider_id=provider_id,
        model_name=model_name,
        base_url="http://model.test",
        api_key="k",
        context_length=8192,
    )


_MAIN = _cfg("main-p", "main-model")
_PLAN = _cfg("plan-p", "plan-model")
_REVIEW = _cfg("review-p", "review-model")
_PICKED = _cfg("picked-p", "picked-model")


@pytest.fixture
def world(monkeypatch):
    from core.models import config as config_module

    built: list[tuple[str, object]] = []

    def build(cfg, *, mode=None, stream=True):  # noqa: ANN001, ANN202
        built.append((cfg.model_name, mode))
        return SimpleNamespace(model=cfg.model_name, mode=mode, context_size=8192)

    def default(cfg=None, disable_thinking=False, reasoning_effort=None, stream=False):  # noqa: ANN001, ANN202
        return build(_MAIN, mode="fast" if disable_thinking else reasoning_effort)

    def role_build(**kwargs):  # noqa: ANN003, ANN202 - the pre-fix factory's role constructor
        built.append((kwargs["model"], None))
        return SimpleNamespace(model=kwargs["model"], mode=None, context_size=8192)

    monkeypatch.setattr(chat_models, "build_model_for_mode", build)
    monkeypatch.setattr(chat_models, "get_default_model", default)
    monkeypatch.setattr(chat_models, "make_chat_model", role_build)
    monkeypatch.setattr(factory_selection, "get_default_model", default, raising=False)
    monkeypatch.setattr(factory_selection, "make_chat_model", role_build, raising=False)
    monkeypatch.setattr(failover, "with_failover", lambda model, *a, **k: model)

    roles = {"main_agent": _MAIN, "plan_agent": _PLAN, "loop_reviewer": _REVIEW}
    providers = {cfg.provider_id: cfg for cfg in (_MAIN, _PLAN, _REVIEW, _PICKED)}

    class Service:
        version = 7

        @staticmethod
        def get_instance():  # noqa: ANN205
            return _SERVICE

        def ensure_current(self) -> None:
            return None

        def resolve(self, role):  # noqa: ANN001, ANN202
            return roles.get(role)

        def resolve_provider(self, pid):  # noqa: ANN001, ANN202
            return providers.get((pid or "").strip())

        def resolve_failover_chain(self, primary):  # noqa: ANN001, ANN202
            return [primary]

    _SERVICE = Service()
    monkeypatch.setattr(config_module, "ModelConfigService", Service)
    state = model_cache.process_state()
    monkeypatch.setattr(state, "model_cache", {})
    monkeypatch.setattr(state, "cached_version", -1)
    return SimpleNamespace(built=built, roles=roles)


async def _run(request: AgentRequest, *, context_provider="", context_chat_mode=None, enable_thinking=True):
    """Assemble like the factory, then reply once like the hook adapter does."""
    pinned, model = await factory_selection.model_selection(
        request,
        _elapsed=lambda: "0ms",
        _log=logging.getLogger("test"),
        _shared_subagent_cfg=None,
    )
    # ``middleware_stack`` seeds the runtime state from the request; the per-reply
    # request context then overwrites an unpinned run's provider (loops send none).
    state = SimpleNamespace(
        model_pinned=pinned,
        model_provider_id=request.model_provider_id or "",
        chat_mode=request.chat_mode,
        enable_thinking=True,
    )
    if not pinned:
        state.model_provider_id = context_provider
    if context_chat_mode is not None:
        state.chat_mode = context_chat_mode
    state.enable_thinking = enable_thinking
    agent = SimpleNamespace(model=model, state=state)
    decision = select_model(
        Invocation.create(
            stage=HookStage.BEFORE_RUN,
            run_id="",
            operation_name="agent_reply",
            data={"runtime": model_selection_input(agent)},
        )
    )
    apply_model_selection(agent, SimpleNamespace(data=dict(decision.patch or {}), run_id=""))
    return model, agent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_kwargs, role_model",
    [
        ({"plan_mode": True, "chat_mode": "high"}, "plan-model"),
        ({"model_role": "loop_reviewer", "chat_mode": "medium"}, "review-model"),
        ({"model_role": "loop_reviewer", "chat_mode": "fast"}, "review-model"),
    ],
)
async def test_role_runs_are_sent_to_the_role_model(world, request_kwargs, role_model):
    assembled, agent = await _run(AgentRequest(**request_kwargs))

    assert agent.model.model == role_model
    assert agent.model.mode == request_kwargs["chat_mode"]
    # The run is labelled with the provider it actually calls (vision, budget, usage).
    assert agent.state.model_provider_id == world.roles[
        request_kwargs.get("model_role") or "plan_agent"
    ].provider_id
    assert agent.model is assembled


@pytest.mark.asyncio
async def test_selected_provider_still_wins_over_the_role(world):
    assembled, agent = await _run(
        AgentRequest(plan_mode=True, model_provider_id="picked-p", chat_mode="low"),
        context_provider="picked-p",
    )
    assert agent.model.model == "picked-model" and agent.model.mode == "low"
    assert agent.state.model_pinned is False


@pytest.mark.asyncio
async def test_unassigned_role_falls_back_to_the_main_model(world):
    del world.roles["loop_reviewer"]
    _, agent = await _run(AgentRequest(model_role="loop_reviewer", chat_mode="medium"))
    assert agent.model.model == "main-model"
    assert agent.state.model_pinned is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_kwargs",
    [
        {"model_provider_id": "picked-p", "chat_mode": "high"},
        {"model_provider_id": "", "chat_mode": "medium"},
        {"model_provider_id": "", "chat_mode": "max"},
    ],
)
async def test_unpinned_runs_are_assembled_on_the_instance_before_run_keeps(world, request_kwargs):
    context = {"context_provider": request_kwargs["model_provider_id"]}
    assembled, agent = await _run(AgentRequest(**request_kwargs), **context)

    assert agent.model is assembled
    # One construction per (model, mode) for the process, none per turn.
    assert len(world.built) == 1
    again, agent = await _run(AgentRequest(**request_kwargs), **context)
    assert again is assembled and agent.model is assembled
    assert len(world.built) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chat_mode, enable_thinking, expected",
    [(None, True, "medium"), (None, False, "fast"), ("bogus", True, "medium"), ("turbo", True, "turbo")],
)
async def test_missing_chat_mode_follows_the_thinking_switch(world, chat_mode, enable_thinking, expected):
    _, agent = await _run(
        AgentRequest(chat_mode=chat_mode), context_chat_mode=chat_mode, enable_thinking=enable_thinking
    )
    assert agent.model.mode == ("fast" if expected == "turbo" else expected)


@pytest.mark.asyncio
async def test_child_with_its_own_provider_is_built_fresh_and_pinned(world):
    child = SimpleNamespace(temperature=None, max_tokens=None, timeout=None, model_provider_id=None)
    assembled, agent = await _run(AgentRequest(model_provider_id="picked-p", chat_mode="high", user_agent=child))
    assert agent.state.model_pinned is True
    assert agent.model is assembled and agent.model.model == "picked-model"
    assert world.built == [("picked-model", "high")]


def _child(**kwargs) -> SimpleNamespace:
    return SimpleNamespace(**{"temperature": None, "max_tokens": None, "timeout": None, "model_provider_id": None, **kwargs})


def test_tools_are_assembled_for_the_provider_the_model_comes_from(world):
    child = _child(model_provider_id="picked-p")
    shared = _cfg("shared-p", "shared-model")

    def provider(request, shared_cfg=None):  # noqa: ANN001, ANN202
        return factory_selection.run_model_choice(request, shared_cfg).provider_id

    assert provider(AgentRequest(plan_mode=True)) == "plan-p"
    assert provider(AgentRequest(model_role="loop_reviewer")) == "review-p"
    assert provider(AgentRequest(plan_mode=True, model_provider_id="picked-p")) == "picked-p"
    assert provider(AgentRequest(user_agent=child, plan_mode=True)) == "picked-p"
    assert provider(AgentRequest(user_agent=child, model_provider_id="shared-p"), shared) == "shared-p"
    assert provider(AgentRequest()) == ""
    # The provider the child model is actually built from: an unknown child provider
    # falls back to the selection, then the role, then main_agent.
    lost = _child(model_provider_id="gone-p")
    assert provider(AgentRequest(user_agent=lost, model_provider_id="picked-p")) == "picked-p"
    assert provider(AgentRequest(user_agent=lost, plan_mode=True)) == "plan-p"
    assert provider(AgentRequest(user_agent=_child(temperature=0.2))) == "main-p"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_kwargs",
    [
        {"plan_mode": True},
        {"model_provider_id": "picked-p"},
        {"user_agent": _child(model_provider_id="gone-p"), "model_provider_id": "picked-p"},
        {"user_agent": _child(model_provider_id="gone-p"), "plan_mode": True},
        {"user_agent": _child(max_tokens=100)},
    ],
)
async def test_tool_provider_matches_the_model_selection_builds(world, request_kwargs):
    expected = factory_selection.run_model_choice(AgentRequest(**request_kwargs), None).provider_id
    request = AgentRequest(**request_kwargs)
    await _run(request, context_provider=request.model_provider_id or "")
    assert request.model_provider_id == expected

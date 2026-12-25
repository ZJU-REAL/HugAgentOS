"""Agent assembly phase: model selection.

The one place that decides which model a run is sent to, in this order:

1. a child agent with its own provider or parameter overrides, or a child running on
   the selected/shared provider — built fresh for that child and pinned;
2. a run for a model role (``model_role``, or ``plan_agent`` in plan mode) when no
   provider was selected and the role is assigned — the role's model, pinned, and the
   run relabelled with the role's provider;
3. everything else — the model the BEFORE_RUN hook selects, taken from the same cache,
   so the instance the agent is assembled with is the one it runs on.

Unpinned runs are re-selected by BEFORE_RUN on every reply (the request context may move
the provider or mode); pinned runs keep the model chosen here.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from typing import Any

from core.llm.factory.request import AgentRequest


@dataclass(frozen=True)
class RunModelChoice:
    """Which model a run is sent to, decided before anything is built.

    ``config`` is a child agent's configuration (built fresh with ``overrides``);
    otherwise ``role`` is the role assignment the run uses; with neither, the run is
    left to the BEFORE_RUN selection. ``provider_id`` is the provider it calls.
    """

    config: Any = None
    overrides: dict = field(default_factory=dict)
    role: Any = None
    provider_id: str = ""


def _role(request: AgentRequest, service):  # noqa: ANN001, ANN202
    """The role assignment this run asks for, or None when it names none or it is unassigned."""
    role = request.model_role or ("plan_agent" if request.plan_mode else None)
    return service.resolve(role) if role else None


def _child_model_config(request: AgentRequest, shared, selected, role, service):  # noqa: ANN001, ANN202
    """(config, parameter overrides) a child agent is built from, or (None, None).

    The administrator's shared subagent role takes precedence over the child's own
    settings; otherwise its provider/parameter overrides apply on top of the selected
    provider, the run's role, or main_agent.
    """
    if request.user_agent is None:
        return None, None
    if shared is not None:
        return shared, {}
    child = request.user_agent
    temperature = float(child.temperature) if child.temperature is not None else None
    max_tokens = child.max_tokens or None
    timeout = child.timeout or None
    if not (child.model_provider_id or temperature is not None or max_tokens or timeout):
        return selected, {}
    base = (
        (service.resolve_provider(child.model_provider_id) if child.model_provider_id else None)
        or selected
        or role
        or service.resolve("main_agent")
    )
    if base is None:
        return None, None
    overrides = {
        key: value
        for key, value in {
            "temperature": temperature,
            "max_tokens": max_tokens,
            "timeout": timeout,
        }.items()
        if value is not None
    }
    return replace(base, **overrides), overrides


def run_model_choice(request: AgentRequest, shared_subagent_cfg) -> RunModelChoice:  # noqa: ANN001
    """The one decision both tool assembly (vision mode) and model selection read.

    Reads the in-memory configuration snapshot; async callers run it in a worker thread
    or after the snapshot is current.
    """
    from core.models.config import ModelConfigService

    service = ModelConfigService.get_instance()
    selected_id = (request.model_provider_id or "").strip()
    selected = (shared_subagent_cfg or service.resolve_provider(selected_id)) if selected_id else None
    role = None if selected is not None else _role(request, service)
    config, overrides = _child_model_config(request, shared_subagent_cfg, selected, role, service)
    if config is not None:
        return RunModelChoice(config=config, overrides=overrides, provider_id=config.provider_id)
    if role is not None:
        return RunModelChoice(role=role, provider_id=role.provider_id)
    return RunModelChoice(provider_id=selected_id)


async def model_selection(request: AgentRequest, *, _elapsed, _log, _shared_subagent_cfg):
    from core.llm.runtime import model_cache
    from core.models.config import ModelConfigService
    from core.models.selection_hook import chat_mode, resolve_selection

    service = ModelConfigService.get_instance()
    # Every lookup below (selected provider, role, failover chain, main_agent
    # fallback) reads the same snapshot; checking its revision once, in a worker
    # thread, keeps them all in memory instead of on the event loop.
    try:
        await asyncio.to_thread(service.ensure_current)
    except Exception:  # noqa: BLE001 - each lookup below handles its own failure
        pass
    mode = chat_mode(request.chat_mode)
    default_model = None
    pinned = False

    try:
        choice = run_model_choice(request, _shared_subagent_cfg)
        if choice.config is not None:
            from core.models.chat_models import build_model_for_mode
            from core.models.failover import with_failover

            child_cfg, overrides = choice.config, choice.overrides
            # Built in this child's own event loop; parameter overrides must
            # survive on_reply, so the child is pinned to it.
            default_model = with_failover(
                build_model_for_mode(child_cfg, mode=mode, stream=True),
                child_cfg,
                mode=mode,
                parameter_overrides=overrides,
            )
            request.model_provider_id = child_cfg.provider_id
            _log.info(
                "[factory] child model: %s (overrides=%s)", child_cfg.model_name, overrides or "-"
            )
        elif choice.role is not None:
            role = choice.role
            default_model = model_cache.get_provider_model(role.provider_id, mode=mode)
            request.model_provider_id = role.provider_id
            request.model_name = role.model_name
            _log.info("[factory] role model: %s", role.model_name)
        pinned = default_model is not None
    except Exception as exc:  # noqa: BLE001 - the run falls back to the default selection
        _log.warning("[factory] model resolve failed: %s, falling back", exc)

    if default_model is None:
        default_model = model_cache.model_for_selection(
            resolve_selection({"model_provider_id": request.model_provider_id, "chat_mode": mode})
        )

    if request.run_id:
        from core.models.usage import instrument_model_usage

        instrument_model_usage(default_model)

    _log.info("[factory] +%s model resolved", _elapsed())

    return (
        pinned,
        default_model,
    )

"""Per-turn intent recognition for the ``auto`` chat mode."""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from core.chat import mode_route_decision as decision, mode_router
from core.chat.constants import CAUSE_ROUTER_ERROR, INTENT_ROUTER_ROLE_KEY, ROUTED_SLUG_KEY, ROUTE_SOURCE_FALLBACK
from core.db.threads import run_db, run_in_session
from core.harness.constants import SOURCE_INTENT_ROUTER
from core.llm.constants import CAUSE_MODEL_ERROR

logger = logging.getLogger(__name__)

# Evidence attributes the manifest-bound agent rewrites while preparing a
# request. The probe restores them so the main request publishes its own.
_EVIDENCE_ATTRS = ("_jx_context_assembly", "_jx_execution_manifest")
_MISSING = object()


@dataclass
class RouteTurn:
    tool_id: str
    question: str
    plan: Optional[mode_router.RoutePlan] = None
    result: Optional[Dict[str, Any]] = None
    settled: bool = False

    @property
    def provisional_slug(self) -> str:
        if self.result is not None:
            return str(self.result["mode_slug"])
        assert self.plan is not None
        return self.plan.provisional_slug


def _question(turn: Any) -> str:
    return str(getattr(turn, "user_message", "") or "")


def _plan(db, context: Dict[str, Any], question: str) -> mode_router.RoutePlan:
    return mode_router.plan_route(db, context, question)


async def start(turn: Any) -> Optional[RouteTurn]:
    """Open routing for this turn, or return None when the turn is not ``auto``."""
    context = turn.context
    if not mode_router.is_auto(context) or bool(context.get("plan_chat")):
        return None
    if (stored := mode_router.stored_route(context)) is not None:
        return RouteTurn(
            tool_id=str(stored.get("tool_id") or "") or f"intent_{uuid.uuid4().hex}",
            question=_question(turn), result=mode_router.public_result(stored), settled=True,
        )
    question = _question(turn)
    try:
        plan = await run_in_session(_plan, context, question)
    except Exception:  # noqa: BLE001
        logger.warning("[intent_router] planning failed; using the fallback mode", exc_info=True)
        plan = mode_router.RoutePlan(tool_id=f"intent_{uuid.uuid4().hex}", question=question, strategy="smart_keep")
        plan.decided_slug, plan.decided_source, plan.decided_cause = plan.fallback_slug, ROUTE_SOURCE_FALLBACK, CAUSE_ROUTER_ERROR
    route = RouteTurn(tool_id=plan.tool_id, question=question, plan=plan)
    if not plan.needs_model:
        route.result, route.settled = decision.decided_result(plan), True
    context[ROUTED_SLUG_KEY] = route.provisional_slug
    return route


def call_event(route: RouteTurn) -> Dict[str, Any]:
    return mode_router.tool_call_event(route.tool_id, route.question)


def result_event(route: RouteTurn) -> Dict[str, Any]:
    assert route.result is not None
    return mode_router.tool_result_event(route.tool_id, route.result)


async def decide(turn: Any, route: RouteTurn) -> str:
    """Finish routing (asking the model if needed), persist it, and return the final slug."""
    if route.result is None:
        assert route.plan is not None
        route.result = decision.resolve_outcome(route.plan, await _ask_model(turn, route.plan))
    mode_router.apply_to_context(turn.context, route.result, route.tool_id)
    run_id, owner = str(turn.context.get("run_id") or ""), str(turn.context.get("journal_owner") or "")
    if run_id and owner:
        try:
            await run_db(mode_router.persist_route, run_id, owner, route.result, route.tool_id)
        except Exception:  # noqa: BLE001
            logger.warning("[intent_router] could not persist the route run=%s", run_id, exc_info=True)
    return str(route.result["mode_slug"])


async def _ask_model(turn: Any, plan: mode_router.RoutePlan) -> decision.ModelOutcome:
    started = time.monotonic()
    try:
        # No session: the strategy prompt comes from the per-revision prompt cache.
        instruction = await run_db(decision.build_instruction, plan)
        model, dedicated = await _routing_model(turn)
        messages, tools = await _request_input(turn, instruction)
        if dedicated:
            messages = _fit_window(messages, tools, model, instruction)
    except Exception:  # noqa: BLE001
        logger.warning("[intent_router] could not build the recognition request", exc_info=True)
        return decision.ModelOutcome(error=CAUSE_MODEL_ERROR, latency_ms=_elapsed(started))
    return await _call(turn, model, messages, tools, timeout_s=plan.timeout_ms / 1000.0, started=started)


def _elapsed(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


async def _routing_model(turn: Any):
    from core.llm.runtime import one_shot

    state = getattr(turn.agent, "state", None)
    provider_id = str(getattr(state, "model_provider_id", "") or turn.context.get("model_provider_id") or "")
    return await one_shot.resolve_side_model(INTENT_ROUTER_ROLE_KEY, provider_id)


async def _request_input(turn: Any, instruction: str):
    from agentscope.message import UserMsg
    from core.llm.runtime import stream_loop

    agent = turn.agent
    state = agent.state
    eff_msg = turn.user_message if turn.context.get("project_init") else None
    session_messages, last_user_text = stream_loop.effective_session_messages(turn.session_messages, eff_msg)
    try:
        state.apply_request_context(turn.context, last_user_text)
    except Exception:  # noqa: BLE001
        logger.debug("[intent_router] apply_request_context failed", exc_info=True)
    saved_context = list(state.context)
    saved_attrs = {name: getattr(agent, name, _MISSING) for name in _EVIDENCE_ATTRS}
    listener = getattr(agent, "_jx_context_manifest_listener", None)
    agent._jx_context_manifest_listener = None
    try:
        if (user_msg := await stream_loop.load_request_input(agent, session_messages)) is not None:
            state.context.append(user_msg)
        model_input = await agent._prepare_model_input()
    finally:
        state.context = saved_context
        agent._jx_context_manifest_listener = listener
        for name, value in saved_attrs.items():
            if value is _MISSING:
                if hasattr(agent, name):
                    delattr(agent, name)
            else:
                setattr(agent, name, value)
    return list(model_input["messages"]) + [UserMsg(name="user", content=instruction)], model_input.get("tools") or []


def _msg_tokens(msg: Any) -> int:
    from core.llm.context.content import estimate_context_tokens

    dump = getattr(msg, "model_dump", None)
    return estimate_context_tokens(dump() if callable(dump) else str(msg))


def _fit_window(messages: List[Any], tools: List[Any], model: Any, instruction: str) -> List[Any]:
    from core.llm.context.content import estimate_context_tokens
    from core.models.context_window import usable_context_window

    window = int(getattr(model, "context_size", 0) or 0)
    if window <= 0:
        return messages
    budget = usable_context_window(window) - estimate_context_tokens(tools)
    sizes = [_msg_tokens(m) for m in messages]
    total = sum(sizes)
    if total <= budget:
        return messages
    head = 0
    while head < len(messages) and getattr(messages[head], "role", "") == "system":
        head += 1
    out, kept_sizes = list(messages), list(sizes)
    while total > budget and len(out) - head > 2:
        total -= kept_sizes.pop(head)
        out.pop(head)
    logger.info("[intent_router] trimmed history to %d messages for window=%d", len(out), window)
    return out


async def _call(turn, model, messages, tools, *, timeout_s: float, started: float):
    from core.llm.runtime import one_shot

    return await one_shot.call_once(
        model, messages, tools, run_id=str(turn.context.get("run_id") or ""),
        source=SOURCE_INTENT_ROUTER, role=INTENT_ROUTER_ROLE_KEY, timeout_s=timeout_s, started=started,
    )

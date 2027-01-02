"""Hand a finished turn's evidence to the evolution loop after the stream closes."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from core.agent.turn.memory import retrieval
from core.evolution import prefs
from core.evolution.constants import EV_MEMORY_RETRIEVED, EV_SKILL_SELECTED, PRIVACY_TENANT
from core.evolution.cycle import trigger
from core.evolution.evidence import trace_assembler
from core.evolution.evidence.events import TraceSink
from core.evolution.settlement import settlement_runner
from core.evolution.settlement.settlement import pending_payload
from core.foundation.db.threads import run_db

logger = logging.getLogger(__name__)


def evolution_pending_marker(context: Dict[str, Any], memory_write_enabled: bool):
    """Marker for the closing frame so the client can draw the skeleton card.

    The turn's real outcome is not knowable yet — memory writes are scheduled
    after the stream closes — so all we can honestly say here is "settling, and
    these are the mechanisms that might report".
    """
    message_id = str(context.get("message_id") or "")
    if not message_id or not memory_write_enabled:
        # Without memory writes there is nothing a turn can settle to, so there
        # is nothing for the client to watch.
        return None
    try:
        return pending_payload(message_id=message_id)
    except Exception:  # pragma: no cover - defensive
        return None


def _runtime_evidence_agent(agent: Any) -> Any:
    """Unwrap streaming/decorator agents to the owner of frozen run evidence."""
    current = agent
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if hasattr(current, "_jx_asset_bundle") or hasattr(current, "_jx_skill_selection"):
            return current
        nested = getattr(current, "agent", None)
        if nested is None or nested is current:
            break
        current = nested
    return current


async def assemble_episode_after_turn(
    *,
    message_id: str,
    run_id: str,
    chat_id: str,
    user_id: str,
    objective: str,
    agent: Any = None,
    memory_task: Any = None,
    memory_write_enabled: bool = False,
) -> None:
    """Assemble the finished turn's Episode and hand it to settlement.

    Runs in the post-turn background task: the user already has their answer,
    and evidence assembly must never be able to delay or fail a turn. Every
    failure mode here degrades to "no Episode for this run", which the console
    shows honestly rather than papering over.

    Only in-memory evidence is read on the event loop; every query and write
    runs in a worker thread.
    """
    if not message_id:
        return

    try:
        evidence_agent = _runtime_evidence_agent(agent)
        bundle = getattr(
            evidence_agent, "evidence_bundle", getattr(evidence_agent, "_jx_asset_bundle", None)
        )
        available_skills = getattr(evidence_agent, "_jx_skill_selection", None)
        # The rendered memory block has already discarded ids, scores and ranks;
        # the retrieval task's recorded result is the only place they still exist.
        recalled = retrieval.get_last_retrieval(memory_task)
        # This coroutine outlives the turn: let go of the agent (history, toolkit,
        # model) and the retrieval task before waiting on threads.
        agent = evidence_agent = memory_task = None

        await run_db(
            _record_episode,
            TraceSink(run_id=run_id, message_id=message_id, chat_id=chat_id, user_id=user_id),
            objective=objective,
            bundle=bundle,
            retrieval_payload=recalled.to_event_payload() if recalled is not None else None,
            selection_payload=available_skills,
            memory_write_enabled=memory_write_enabled,
        )

        # Consider running a cycle now that new evidence exists. This user's own
        # loop runs in every edition and dispatches itself to an executor; the
        # fleet-wide check is one indexed count, run off the loop, and when it
        # says yes that same worker thread runs the cycle.
        trigger.schedule_personal(user_id)
        # The default executor, not run_db's request pool: when a cycle is due it
        # runs in this thread for as long as it takes.
        await asyncio.to_thread(trigger.schedule_if_due)
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("[evolution] episode assembly skipped: %s", exc)


def _record_episode(
    sink: TraceSink,
    *,
    objective: str,
    bundle: Any,
    retrieval_payload: Optional[Dict[str, Any]],
    selection_payload: Optional[Dict[str, Any]],
    memory_write_enabled: bool,
) -> None:
    """Write the turn's events through ``sink`` and join them into its Episode (blocking)."""
    if retrieval_payload is not None:
        sink.append(EV_MEMORY_RETRIEVED, retrieval_payload, asset_kind="memory")
    # Ordered tool calls, read back from the log this run already wrote.
    # Without them an episode carries no tool sequence and the promotion chain
    # has nothing to distil.
    trace_assembler.emit_tool_events(sink)
    # Which skills were considered, chosen, and rejected — the rejects are the
    # negative examples skill attribution is built on.
    if selection_payload is not None:
        sink.append(EV_SKILL_SELECTED, selection_payload, asset_kind="skill")

    # Stamp the user's contribution choice onto the episode. Doing it at write
    # time means the decision is fixed by what the user had agreed to *at that
    # moment*, rather than being re-evaluated later against a setting they may
    # since have changed.
    privacy_class = prefs.resolve_for_user(sink.user_id).get("privacy_class", PRIVACY_TENANT)
    episode_id = trace_assembler.assemble_episode(
        sink,
        objective=objective,
        bundle=bundle,
        privacy_class=privacy_class,
    )

    # Hand the evidence side to the settlement runner. It settles once the
    # memory write pipeline reports what it actually wrote — the only party that
    # knows. Which skills the turn opened and which profile governed it stay on
    # the episode, where the retirement engine reads them; they are not on the
    # card.
    settlement_runner.register_turn(
        message_id=sink.message_id,
        episode_id=episode_id or "",
        expects_memory=memory_write_enabled,
    )

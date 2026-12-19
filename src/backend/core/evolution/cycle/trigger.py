"""Threshold + debounce automatic trigger for evolution cycles."""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Optional, Tuple

from core.db.engine import SessionLocal
from core.infra.time import utc_now as _now

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = (os.getenv(name, "") or "").strip().lower()
    return default if not raw else raw in ("1", "true", "yes", "on")


AUTO_TRIGGER_ENABLED = _env_bool("EVOLUTION_AUTO_TRIGGER", True)
MIN_NEW_EPISODES = _env_int("EVOLUTION_TRIGGER_MIN_EPISODES", 5)
DEBOUNCE_SECONDS = _env_int("EVOLUTION_TRIGGER_DEBOUNCE_S", 600)


def _episode_count() -> int:
    from core.db.models.evolution import EvolutionEpisode
    from core.evolution.constants import PRIVACY_PRIVATE

    with SessionLocal() as db:
        return db.query(EvolutionEpisode).filter(EvolutionEpisode.privacy_class != PRIVACY_PRIVATE).count()


def _dispatch_bg(fn: Callable[[], Any]) -> None:
    try:
        import asyncio

        asyncio.get_running_loop().run_in_executor(None, fn)
    except RuntimeError:
        fn()


def should_trigger(*, now: Optional[datetime] = None) -> Tuple[bool, str]:
    """Return ``(decision, reason)`` for whether an evolution cycle should run now."""
    if not AUTO_TRIGGER_ENABLED:
        return False, "auto_trigger_disabled"

    state = process_state()
    with state.state_lock:
        if state.running:
            return False, "cycle_already_running"
        last_at, last_count = state.last_cycle_at, state.last_cycle_episode_count

    moment = now or _now()
    if last_at is not None:
        elapsed = (moment - last_at).total_seconds()
        if elapsed < DEBOUNCE_SECONDS:
            return False, f"debounce:{int(DEBOUNCE_SECONDS - elapsed)}s"

    try:
        total = _episode_count()
    except Exception as exc:
        logger.debug("[evo-trigger] episode count failed: %s", exc)
        return False, "count_unavailable"

    new_since = total - last_count
    if new_since < MIN_NEW_EPISODES:
        return False, f"insufficient_new_evidence:{new_since}/{MIN_NEW_EPISODES}"
    return True, f"ready:{new_since}_new_episodes"


def _mark_started(total: int, *, now: Optional[datetime] = None) -> None:
    state = process_state()
    with state.state_lock:
        state.running = True
        state.last_cycle_at = now or _now()
        state.last_cycle_episode_count = total


def _mark_finished() -> None:
    state = process_state()
    with state.state_lock:
        state.running = False


def run_cycle_if_due(*, limit: int = 400) -> Optional[Dict[str, Any]]:
    """Run an evolution cycle synchronously when due; never raises."""
    due, reason = should_trigger()
    if not due:
        logger.debug("[evo-trigger] skipped: %s", reason)
        return None

    try:
        total = _episode_count()
    except Exception:
        total = process_state().last_cycle_episode_count

    _mark_started(total)
    try:
        from core.evolution.cycle.loop import run_evolution_cycle

        report = run_evolution_cycle(limit=limit)
        logger.info(
            "[evo-trigger] cycle ran: patterns=%s candidates=%s no_update=%s",
            report.get("patterns"), len(report.get("candidates") or []), report.get("no_update"),
        )
        return report
    except Exception as exc:
        logger.warning("[evo-trigger] cycle failed: %s", exc)
        return None
    finally:
        _mark_finished()


def schedule_personal(user_id: str) -> bool:
    """Debounce and schedule a personal evolution cycle for one user."""
    if not user_id or not AUTO_TRIGGER_ENABLED:
        return False

    moment = _now()
    state = process_state()
    with state.state_lock:
        last = state.personal_last_run.get(user_id)
        if last is not None and (moment - last).total_seconds() < DEBOUNCE_SECONDS:
            return False
        state.personal_last_run[user_id] = moment

    def _run() -> None:
        try:
            from core.evolution.profiles.personal import run_personal_cycle

            report = run_personal_cycle(user_id)
            if report.get("candidates"):
                logger.info("[evo-trigger] personal cycle for %s produced %d candidate(s)", user_id, len(report["candidates"]))
        except Exception as exc:
            logger.warning("[evo-trigger] personal cycle failed for %s: %s", user_id, exc)

    _dispatch_bg(_run)
    return True


def schedule_if_due(*, limit: int = 400) -> bool:
    """Fire-and-forget post-response hook; returns whether a cycle was scheduled."""
    due, reason = should_trigger()
    if not due:
        logger.debug("[evo-trigger] not scheduling: %s", reason)
        return False
    _dispatch_bg(lambda: run_cycle_if_due(limit=limit))
    return True


def status() -> Dict[str, Any]:
    """Return current trigger status for the console."""
    due, reason = should_trigger()
    state = process_state()
    with state.state_lock:
        last_at, last_count = state.last_cycle_at, state.last_cycle_episode_count
    return {
        "enabled": AUTO_TRIGGER_ENABLED,
        "due": due,
        "reason": reason,
        "min_new_episodes": MIN_NEW_EPISODES,
        "debounce_seconds": DEBOUNCE_SECONDS,
        "last_cycle_at": last_at.isoformat() if last_at else None,
        "episodes_at_last_cycle": last_count,
    }


def reset_for_tests() -> None:
    state = process_state()
    with state.state_lock:
        state.last_cycle_at = None
        state.last_cycle_episode_count = 0
        state.running = False
        state.personal_last_run.clear()


@dataclass
class TriggerState:
    state_lock: object = field(default_factory=threading.Lock)
    personal_last_run: Dict[str, datetime] = field(default_factory=dict)
    last_cycle_at: Optional[datetime] = None
    last_cycle_episode_count: int = 0
    running: object = False


_STATE = TriggerState()


def process_state() -> TriggerState:
    return _STATE

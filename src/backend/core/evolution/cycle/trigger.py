"""Threshold + debounce automatic trigger for evolution cycles."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Optional, Tuple

from core.evolution.constants import LOOP_ENABLED_KEY, PRIVACY_PRIVATE
from core.evolution.cycle.loop import run_evolution_cycle
from core.evolution.cycle.personal import run_personal_cycle
from core.evolution.edition import cross_user_mining_available
from core.evolution.prefs import resolve_prefs
from core.foundation.config.store.system_config import SystemConfigService
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models.evolution import EvolutionEpisode
from core.foundation.infra import redis as infra_redis
from core.foundation.infra.time import utc_now as _now
from sqlalchemy import literal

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
_CLAIM_PREFIX = "evolution:trigger:"
_CLAIM_SLACK_S = 5


def loop_enabled() -> bool:
    """The administrator's master switch of the learning loop (on unless switched off)."""
    return SystemConfigService.get_instance().is_on(LOOP_ENABLED_KEY)


def _episode_count() -> int:
    """New minable episodes since this process last ran a cycle, counted no further than a cycle needs.

    Before its first cycle a process counts from its own start: a restart is not new evidence, and
    the nightly run covers whatever was left.
    """

    state = process_state()
    with state.state_lock:
        since = state.last_cycle_at or state.started_at
    with SessionLocal() as db:
        # Spelled out in the statement, so the partial index over these rows always applies.
        private = literal(PRIVACY_PRIVATE, literal_execute=True)
        return len(
            db.query(EvolutionEpisode.episode_id)
            .filter(EvolutionEpisode.privacy_class != private, EvolutionEpisode.created_at > since)
            .limit(MIN_NEW_EPISODES)
            .all()
        )


def _claim_window(name: str) -> bool:
    """Whether this process is the first of all workers to run cycle ``name`` in this debounce window.

    Without a shared store there is one process, and a store that fails must not stop evolution: in
    both cases the per-process debounce alone decides.
    """

    if not infra_redis.redis_configured():
        return True
    try:
        with infra_redis.create_sync_client() as client:
            # Slightly shorter than the debounce, so the winner's own next cycle is not refused.
            return bool(
                client.set(
                    f"{_CLAIM_PREFIX}{name}",
                    "1",
                    nx=True,
                    ex=max(1, DEBOUNCE_SECONDS - _CLAIM_SLACK_S),
                )
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[evo-trigger] claim of %s failed, running anyway: %s", name, exc)
        return True


def _dispatch_bg(fn: Callable[[], Any]) -> None:
    try:
        asyncio.get_running_loop().run_in_executor(None, fn)
    except RuntimeError:
        fn()


def should_trigger(*, now: Optional[datetime] = None) -> Tuple[bool, str]:
    """Return ``(decision, reason)`` for whether an evolution cycle should run now."""
    if not AUTO_TRIGGER_ENABLED:
        return False, "auto_trigger_disabled"
    if not loop_enabled():
        return False, "loop_disabled"

    state = process_state()
    with state.state_lock:
        if state.running:
            return False, "cycle_already_running"
        last_at = state.last_cycle_at

    moment = now or _now()
    if last_at is not None:
        elapsed = (moment - last_at).total_seconds()
        if elapsed < DEBOUNCE_SECONDS:
            return False, f"debounce:{int(DEBOUNCE_SECONDS - elapsed)}s"

    try:
        new_since = _episode_count()
    except Exception as exc:
        logger.debug("[evo-trigger] episode count failed: %s", exc)
        return False, "count_unavailable"

    if new_since < MIN_NEW_EPISODES:
        return False, f"insufficient_new_evidence:{new_since}/{MIN_NEW_EPISODES}"
    return True, f"ready:{new_since}_new_episodes"


def _mark_started(*, now: Optional[datetime] = None) -> None:
    state = process_state()
    with state.state_lock:
        state.running = True
        state.last_cycle_at = now or _now()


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

    _mark_started()
    try:
        if not _claim_window("fleet"):
            logger.debug("[evo-trigger] another worker is running this cycle")
            return None

        report = run_evolution_cycle(limit=limit)
        logger.info(
            "[evo-trigger] cycle ran: patterns=%s candidates=%s no_update=%s",
            report.get("patterns"),
            len(report.get("candidates") or []),
            report.get("no_update"),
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
        if not loop_enabled():
            return
        try:
            if not resolve_prefs(user_id)["enabled"]:
                return  # the cycle would probe the models first and then find this out
            if not _claim_window(f"user:{user_id}"):
                return

            report = run_personal_cycle(user_id)
            if report.get("candidates"):
                logger.info(
                    "[evo-trigger] personal cycle for %s produced %d candidate(s)",
                    user_id,
                    len(report["candidates"]),
                )
        except Exception as exc:
            logger.warning("[evo-trigger] personal cycle failed for %s: %s", user_id, exc)

    _dispatch_bg(_run)
    return True


def schedule_if_due(*, limit: int = 400) -> bool:
    """Fire-and-forget post-response hook; returns whether a cycle was scheduled."""
    if not cross_user_mining_available():
        return False  # the cycle would refuse to run: do not count episodes after every turn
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
        last_at = state.last_cycle_at
    return {
        "enabled": AUTO_TRIGGER_ENABLED,
        "due": due,
        "reason": reason,
        "min_new_episodes": MIN_NEW_EPISODES,
        "debounce_seconds": DEBOUNCE_SECONDS,
        "last_cycle_at": last_at.isoformat() if last_at else None,
    }


def reset_for_tests() -> None:
    state = process_state()
    with state.state_lock:
        state.last_cycle_at = None
        state.started_at = _now()
        state.running = False
        state.personal_last_run.clear()


@dataclass
class TriggerState:
    state_lock: object = field(default_factory=threading.Lock)
    personal_last_run: Dict[str, datetime] = field(default_factory=dict)
    last_cycle_at: Optional[datetime] = None
    started_at: datetime = field(default_factory=_now)
    running: object = False


_STATE = TriggerState()


def process_state() -> TriggerState:
    return _STATE

"""Synchronous transaction boundary behind the tool effect gateway."""

from __future__ import annotations

from datetime import datetime
from typing import Callable

from core.db.engine import SessionLocal
from core.infra.time import utc_now
from core.runs.journal import RunJournal
from core.runs.tool_effects import (
    intent_transactions,
    invocation_claims,
    recovery_claims,
    result_transactions,
    retention,
)
from sqlalchemy.orm import sessionmaker


class ToolEffectJournal:
    """Small synchronous transaction boundary behind the async gateway."""

    def __init__(
        self,
        session_factory: sessionmaker = SessionLocal,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._sessions = session_factory
        self._clock = clock
        self._runs = RunJournal(session_factory, clock=clock)

    _intent_from_row = staticmethod(intent_transactions.intent_from_row)
    _terminal_row = staticmethod(intent_transactions.terminal_row)
    _decision_from_terminal = staticmethod(intent_transactions.decision_from_terminal)
    _validate_identity = staticmethod(intent_transactions.validate_identity)
    _existing_decision = intent_transactions.existing_decision
    begin_intent = intent_transactions.begin_intent

    acquire_invocation_claim = invocation_claims.acquire_invocation_claim
    renew_invocation_claim = invocation_claims.renew_invocation_claim
    renew_recovery_claim = invocation_claims.renew_recovery_claim
    _intent_run_id = invocation_claims.intent_run_id
    abandon_invocation_claim = invocation_claims.abandon_invocation_claim

    _append_event = result_transactions.append_event
    _mark_unknown_locked = result_transactions.mark_unknown_locked
    _commit_result_locked = result_transactions.commit_result_locked
    commit_result = result_transactions.commit_result
    mark_unknown = result_transactions.mark_unknown
    terminal_decision = result_transactions.terminal_decision
    pending_effect_ids = result_transactions.pending_effect_ids

    prune_settled = retention.prune_settled
    settle_terminal_run_intent = retention.settle_terminal_run_intent

    claim_recovery_intent = recovery_claims.claim_recovery_intent
    commit_recovered_result = recovery_claims.commit_recovered_result
    release_recovery_claim = recovery_claims.release_recovery_claim

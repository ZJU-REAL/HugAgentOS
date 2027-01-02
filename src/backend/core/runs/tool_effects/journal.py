"""Synchronous transaction boundary behind the tool effect gateway."""

from __future__ import annotations

from core.runs.tool_effects.intent_transactions import IntentTransactions
from core.runs.tool_effects.invocation_claims import InvocationClaims
from core.runs.tool_effects.recovery_claims import RecoveryClaims
from core.runs.tool_effects.retention import Retention


class ToolEffectJournal(IntentTransactions, InvocationClaims, RecoveryClaims, Retention):
    """Everything the gateway and the recovery sweep may do to the ledger.

    Each parent is one group of transactions on the same rows: recording an intent,
    keeping a claim, settling an effect from its result or from recovery, and pruning.
    """

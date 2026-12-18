"""Run ownership, receipts and recovery decisions shared by journal transactions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


class RunJournalError(RuntimeError):
    pass


class RunNotFound(RunJournalError):
    pass


class RunLeaseLost(RunJournalError):
    pass


class RunAlreadyExists(RunJournalError):
    """A caller-scoped run identity was already accepted durably."""


@dataclass(frozen=True)
class DurableRunBinding:
    run_id: str
    owner: str
    chat_id: str


@dataclass(frozen=True)
class JournalReceipt:
    run_id: str
    operation_seq: int
    snapshot_version: int
    phase: str


@dataclass(frozen=True)
class RecoveryDecision:
    run_id: str
    chat_id: str
    user_id: str
    message_id: str
    action: str
    phase: str
    snapshot: Mapping[str, Any]
    request_payload: Mapping[str, Any]



"""Run ownership, receipts and recovery decisions shared by journal transactions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional


class RunJournalError(RuntimeError):
    pass


class RunNotFound(RunJournalError):
    pass


class RunLeaseLost(RunJournalError):
    pass


@dataclass(frozen=True)
class NewRun:
    """A run as it is accepted, before any worker holds it.

    The chat fields are set only by a run that writes a chat's main reply.
    """

    run_id: str
    message_id: str
    chat_id: str
    user_id: str
    request_payload: Mapping[str, Any]
    recovery_snapshot: Optional[Mapping[str, Any]] = None
    user_message_id: Optional[str] = None
    user_chat_seq: Optional[int] = None
    assistant_chat_seq: Optional[int] = None
    writer_slot: Optional[str] = None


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

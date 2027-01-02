"""Joining a confirmation and waiting for its answer.

Calls that ask the same thing share one question: the first publishes it, every one of them
waits, and the last to leave removes it.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

from core.agent.interaction import store as interaction_store
from core.agent.interaction.confirmation import state
from core.agent.interaction.confirmation.shared import (
    grant_matches,
    load_session_grants,
    save_session_grant,
)
from core.workspace.sandbox.constants import (
    DECISION_ALLOW_SESSION,
    DECISION_CHOICE,
    KIND_DESIGN_PICK,
)
from core.workspace.sandbox.permissions.account import read_account_mode


@dataclass(frozen=True)
class Settled:
    """The call has its result already; nobody needs to be asked."""

    result: Any


@dataclass(frozen=True)
class Question:
    """What a call asks: ``key`` tells two questions of a chat apart."""

    chat_key: str
    key: Tuple[str, ...]
    make: Callable[[], state.Pending]
    timeout: float


async def approve_current_policy(chat_id: str, confirm_id: str, info: dict) -> bool:
    """Answer for the account that switched to full access while the question was open."""
    user_id = info.get("_approval_user_id")
    if not user_id or info.get("kind") == KIND_DESIGN_PICK:
        return False
    if await asyncio.to_thread(read_account_mode, user_id, chat_id) != "full":
        return False
    return await interaction_store.decide(
        "confirm", chat_id, confirm_id, {"decision": "allow", "source": "policy"}
    )


@dataclass
class Waiter:
    """One call's place in front of a question, released by :meth:`answer`."""

    question: Question
    confirm_id: str
    pending: state.Pending

    async def answer(
        self, claim: Callable[[state.Pending, Optional[str]], Any]
    ) -> Tuple[Optional[str], Any]:
        """``(decision, what claim made of it)``; the decision is None after a timeout.

        ``claim`` runs under the state lock, so of the calls that share the question exactly
        one can take the action.
        """
        failure: Optional[BaseException] = None
        try:
            await self._wait()
        except (asyncio.CancelledError, Exception) as exc:
            failure = exc

        pending = self.pending
        with state.process_state().LOCK:
            decision = pending.decision
            claimed = claim(pending, decision) if failure is None else None
            last = self._leave()
            signal = self._closing_signal(decision, failure) if last else None
        if signal is not None:
            queue, payload = signal
            try:
                queue.put_nowait(payload)
            except Exception:
                state.logger.warning("[confirm] expire signal put failed", exc_info=True)
        if pending.waiters <= 0:
            await interaction_store.remove("confirm", self.question.chat_key, self.confirm_id)
        if failure is not None:
            raise failure
        return decision, claimed

    async def _wait(self) -> None:
        chat_key, pending = self.question.chat_key, self.pending
        if chat_key != "_nochat_" and pending.kind != KIND_DESIGN_PICK:
            for grant in await load_session_grants(chat_key):
                if grant_matches(
                    grant, pending.kind, pending.logical_path, pending.approval_user_id
                ):
                    await interaction_store.decide(
                        "confirm",
                        chat_key,
                        self.confirm_id,
                        {"decision": DECISION_ALLOW_SESSION},
                    )
        remote = await interaction_store.wait(
            "confirm",
            chat_key,
            self.confirm_id,
            self.question.timeout,
            policy=approve_current_policy,
        )
        if not (decision := remote.get("decision")):
            return
        with state.process_state().LOCK:
            if pending.decision is None:
                pending.decision = decision
                pending.choice = str(remote["option_id"]) if decision == DECISION_CHOICE else None
            state.chat_state(chat_key).last_ts = time.monotonic()
        if decision == DECISION_ALLOW_SESSION:
            scope = state.session_scope(pending.kind, pending.logical_path)
            await save_session_grant(chat_key, pending.kind, scope, pending.approval_user_id)

    def _leave(self) -> bool:
        """Stop waiting (state lock held); True for the last call, which closes the question."""
        self.pending.waiters -= 1
        chat = state.process_state().CHATS.get(self.question.chat_key)
        if self.pending.waiters > 0 or chat is None:
            return False
        chat.pending.pop(self.confirm_id, None)
        if chat.key_index.get(self.question.key) == self.confirm_id:
            chat.key_index.pop(self.question.key, None)
        return True

    def _closing_signal(
        self, decision: Optional[str], failure: Optional[BaseException]
    ) -> Optional[Tuple[asyncio.Queue, Dict[str, Any]]]:
        """Tell the page to take the card away; an answered design picker closes by itself."""
        pending = self.pending
        queue = state.process_state().CHATS[self.question.chat_key].ui_signals
        if queue is None or (pending.kind == KIND_DESIGN_PICK and failure is None):
            return None
        outcome = "timeout" if decision is None else "decided"
        return queue, {
            "confirm_id": self.confirm_id,
            "op": pending.op,
            "logical_path": pending.logical_path,
            "kind": pending.kind,
            "expired": True,
            "outcome": "cancelled" if failure is not None else outcome,
        }


async def join(
    question: Question,
    precheck: Callable[[state.ChatConfirmations], Optional[Settled]],
) -> Settled | Waiter:
    """Wait at an open question with the same key, or publish this one.

    ``precheck`` runs under the state lock and may settle the call without asking.
    """
    now = time.monotonic()
    with state.process_state().LOCK:
        state.forget_idle(now)
        chat = state.chat_state(question.chat_key)
        chat.last_ts = now
        if (settled := precheck(chat)) is not None:
            return settled
        confirm_id = chat.key_index.get(question.key)
        pending = chat.pending.get(confirm_id) if confirm_id else None
        is_new = pending is None or pending.decision is not None
        if is_new:
            confirm_id, pending = uuid.uuid4().hex[:12], question.make()
            chat.pending[confirm_id] = pending
            chat.key_index[question.key] = confirm_id
            if chat.ui_signals is None:
                chat.ui_signals = asyncio.Queue()
        pending.waiters += 1
        waiter = Waiter(question, confirm_id, pending)
    try:
        if is_new:
            await _publish(waiter, chat.ui_signals)
        else:
            while not pending.registered:
                await asyncio.sleep(0.01)
            if pending.registration_error is not None:
                raise pending.registration_error
    except BaseException:
        with state.process_state().LOCK:
            last = waiter._leave()
        if last:
            await interaction_store.remove("confirm", question.chat_key, confirm_id)
        raise
    return waiter


async def _publish(waiter: Waiter, ui_signals: asyncio.Queue) -> None:
    """Store the question for every API worker, then show its card unless policy answers it."""
    chat_key, pending = waiter.question.chat_key, waiter.pending
    info = state.describe(waiter.confirm_id, pending, include_policy=True)
    try:
        await interaction_store.register(
            "confirm", chat_key, waiter.confirm_id, info, waiter.question.timeout
        )
    except BaseException as exc:
        pending.registration_error = exc
        raise
    finally:
        pending.registered = True
    if not await approve_current_policy(chat_key, waiter.confirm_id, info):
        ui_signals.put_nowait({k: v for k, v in info.items() if not k.startswith("_")})

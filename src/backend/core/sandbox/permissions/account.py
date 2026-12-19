"""Account-owned policy. API, visitor and module conversations have independent authority."""

from dataclasses import dataclass

from core.db.models import ChatSession, UserShadow
from core.db.reserved_chats import reserved_chat_owner
from core.harness.registry import client_sessions
from core.harness.tool_call_context import CURRENT_RUN_BINDING
from core.sandbox.permissions import approval
from core.sandbox.permissions.approval import normalize_approval_mode
from core.sandbox.permissions.authority import credential_scoped


def resolve_work_approval_mode(user_id: str | None, chat_id: str | None = None) -> str:
    """Preset for host work: a client-session lease wins over the account setting.

    With ``chat_id`` the lease of that chat applies; without it, the lease bound
    to the running tool's run. A revoked or expired lease raises ValueError
    rather than falling back to the account preset.
    """
    if user_id:
        binding = CURRENT_RUN_BINDING.get()
        run_id = binding[0] if binding and not chat_id else None
        leased = client_sessions.approval_mode(str(user_id), chat_id, run_id)
        if leased is not None:
            return normalize_approval_mode(leased)
    return approval.resolve_approval_mode(None, user_id=user_id)


@dataclass(frozen=True)
class AccountPolicy:
    """The stored facts behind an account-owned chat's preset.

    ``mode`` is None when the account may not answer for the chat (the user or
    chat is gone, the chat belongs to someone else, a reserved surface or an
    API credential). These facts only change through writes that move the
    access revision; a client-session lease is process state with its own
    expiry and is applied live by :meth:`current_mode`.

    ``settled`` is False when the user or chat row was not there. Creating a
    user or chat does not move the access revision, so such an answer holds
    for this dispatch only: a chat whose row commits after the run's first
    tool call is seen on the next one.
    """

    user_id: str
    chat_id: str | None
    mode: str | None
    settled: bool = True

    def current_mode(self) -> str | None:
        if self.mode is None:
            return None
        if self.chat_id:
            leased = client_sessions.approval_mode(self.user_id, self.chat_id)
            if leased is not None:
                return leased
        return self.mode


def account_policy(user_id: str, chat_id: str | None = None) -> AccountPolicy:
    from core.db.engine import SessionLocal

    with SessionLocal() as db:
        user = db.get(UserShadow, user_id)
        if user is None:
            return AccountPolicy(user_id, chat_id, None, settled=False)
        if chat_id:
            chat = db.get(ChatSession, chat_id)
            if chat is None:
                return AccountPolicy(user_id, chat_id, None, settled=False)
            if (
                chat.user_id != user_id
                or chat.deleted_at is not None
                or reserved_chat_owner(chat_id)
                or credential_scoped(chat.extra_data)
            ):
                return AccountPolicy(user_id, chat_id, None)
        # The stored preference itself; settings defaults only concern memory.
        stored = (user.extra_data or {}).get("tool_approval_mode")
    return AccountPolicy(user_id, chat_id, normalize_approval_mode(stored))


def read_account_mode(user_id: str, chat_id: str | None = None) -> str | None:
    return account_policy(user_id, chat_id).current_mode()

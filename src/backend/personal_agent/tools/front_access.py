"""What a tool of the agent's own turn may do, checked at every call.

The tools act only while the turn that runs them still holds its lease (see router/turn.owned), and only
as far as the turn's Grants go."""

from contextlib import contextmanager

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import ChatMessage
from personal_agent.context import AgentContext


class TurnAccess:
    """The guards the tools of one registration share. ident is the Turn they were registered for."""

    def __init__(self, ident, user_id):
        self.ident, self.user_id = ident, user_id

    def turn(self, changes_tasks=False, beat_ok=False):
        """The running turn. changes_tasks: only the user's messages may change tasks; beat_ok also lets
        a proactive check start its one task."""
        from personal_agent.conversation.router.turn import current_turn

        state = current_turn.get()
        if not state or state.id != self.ident:
            raise PermissionError("This conversation turn is not active")
        if (
            changes_tasks
            and not state.grants.change_tasks
            and not (beat_ok and state.grants.create_one_task)
        ):
            raise PermissionError(
                "This turn reports a result; tasks change only on the user's request"
            )
        return state

    @contextmanager
    def checked(self, state, lock=False):
        """A session in which the turn still holds its lease."""
        from personal_agent.conversation.router.turn import owned

        with SessionLocal() as db:
            owned(db, state, lock)
            yield db

    @contextmanager
    def changing(self, state, sources=None):
        """The owner's service and the message the change comes from (the first of sources);
        commits when the block succeeds. Read results inside the block: rows are expired after the commit.
        """
        sources = sources or state.sources()
        with self.checked(state, lock=True) as db:
            yield AgentContext(db, self.user_id, chat_id=state.chat_id), db.get(
                ChatMessage, sources[0].message_id
            )
            db.commit()

    def attended(self):
        """Refuse a change of memory, persona or the list in a turn nobody attends: what a proactive
        check or its task read on the internet, in mail or in chats must not be written down as fact.
        """
        if self.turn().grants.unattended:
            raise PermissionError(
                "A proactive turn does not change memory, persona files or the list"
            )

    def workspace(self):
        """The agent whose workspace files the turn may change."""
        state = self.turn()
        with self.checked(state):
            return state.agent_id

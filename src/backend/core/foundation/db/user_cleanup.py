"""Run what other modules contribute to a user's deletion, within the deleting transaction."""

from typing import Any, Callable

from sqlalchemy import event
from sqlalchemy.orm import Session

_handlers: list[Callable[[Any, Any], None]] = []


def register_user_cleanup(handler: Callable[[Any, Any], None]) -> None:
    if handler not in _handlers:
        _handlers.append(handler)


def install_user_cleanup(user_model):
    @event.listens_for(Session, "before_flush")
    def clean_deleted_users(session, flush_context, instances):
        for instance in tuple(session.deleted):
            if isinstance(instance, user_model):
                for handler in tuple(_handlers):
                    handler(session, instance)

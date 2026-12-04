"""Composition contract for reading the current scheduled task's past results."""
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable, Optional

# (user_id=, chat_id=, limit=, keyword=) -> structured result; synchronous database work.
TaskHistoryQuery = Callable[..., dict[str, Any]]


@dataclass
class TaskHistoryRegistration:
    query: Optional[TaskHistoryQuery] = None


@lru_cache(maxsize=1)
def task_history_registration() -> TaskHistoryRegistration:
    return TaskHistoryRegistration()


def register_task_history(query: TaskHistoryQuery) -> None:
    task_history_registration().query = query


def task_history_query() -> Optional[TaskHistoryQuery]:
    return task_history_registration().query

"""Composition contract for reading the current scheduled task's past results."""
from typing import Any, Callable
from core.harness.registry._slot import SingleSlot

TaskHistoryQuery = Callable[..., dict[str, Any]]
_slot = SingleSlot("query")
task_history_registration = _slot.accessor()
register_task_history = _slot.register
task_history_query = _slot.get

"""The reader behind the built-in ``read_case`` tool."""
from __future__ import annotations
from collections.abc import Callable
from typing import Optional
from core.harness.registry._slot import SingleSlot

CaseReader = Callable[[str, str], Optional[str]]
_slot = SingleSlot("reader")
case_reader_registration = _slot.accessor()
register_case_reader = _slot.register
read_case = _slot.call_fn(default=None)


def has_case_reader() -> bool:
    return _slot.get() is not None

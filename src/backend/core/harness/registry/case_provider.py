"""The reader behind the built-in ``read_case`` tool.

The case library registers a reader that returns one case's full text for a user.
Without a reader the tool is not offered to the model.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

#: (case_id, user_id) -> the case as text, or None when it does not exist or is not visible.
CaseReader = Callable[[str, str], Optional[str]]


@dataclass
class CaseReaderRegistration:
    reader: Optional[CaseReader] = None


@lru_cache(maxsize=1)
def case_reader_registration() -> CaseReaderRegistration:
    return CaseReaderRegistration()


def register_case_reader(fn: CaseReader) -> None:
    """Register from a module's ``setup()``; a later registration replaces the earlier one."""
    case_reader_registration().reader = fn


def has_case_reader() -> bool:
    return case_reader_registration().reader is not None


def read_case(case_id: str, user_id: str) -> Optional[str]:
    """Synchronous: call it off the event loop. None when no reader or no such case."""
    reader = case_reader_registration().reader
    if reader is None:
        return None
    return reader(case_id, user_id)

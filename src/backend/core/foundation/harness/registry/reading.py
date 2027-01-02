"""What installed modules supply to what the agent reads: skills, cases, task history, knowledge bases."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Optional

from core.foundation.harness.registry.slots import BundleSlot, CollectionState, SingleSlot

logger = logging.getLogger(__name__)

# ── SKILL.md: text adapted for the execution host, and text appended to it ──

SkillAppendixProvider = Callable[[str, str, str], Optional[str]]

_skills = CollectionState(adapters=dict, appendices=list)
skill_reading_state = _skills.accessor()


def register_skill_content_adapter(name, adapter):
    _skills.adapters[name] = adapter


def adapt_skill_content(content: str, user_id: str | None) -> str:
    for adapter in tuple(_skills.adapters.values()):
        content = adapter(content, user_id)
    return content


def register_skill_appendix_provider(fn: SkillAppendixProvider) -> None:
    if fn not in _skills.appendices:
        _skills.appendices.append(fn)


def has_skill_appendix_providers() -> bool:
    return bool(_skills.appendices)


def skill_appendix(skill_id: str, user_question: str, user_id: str) -> list[str]:
    texts: list[str] = []
    for provider in tuple(_skills.appendices):
        try:
            text = provider(skill_id, user_question, user_id)
        except Exception:  # noqa: BLE001
            logger.warning("skill appendix provider failed for %s", skill_id, exc_info=True)
            continue
        if text and str(text).strip():
            texts.append(str(text))
    return texts


# ── ``read_case`` ───────────────────────────────────────────────

_cases = SingleSlot("reader")
case_reader_registration = _cases.accessor()
register_case_reader = _cases.register
read_case = _cases.call_fn(default=None)


def has_case_reader() -> bool:
    return _cases.get() is not None


# ── Past results of the running scheduled task ──────────────────

_task_history = SingleSlot("query")
task_history_registration = _task_history.accessor()
register_task_history = _task_history.register
task_history_query = _task_history.get

# ── External knowledge bases ────────────────────────────────────

_retrieval = BundleSlot("request_context", "access_filter")


def register_retrieval_context(provider) -> None:
    _retrieval.request_context = provider


def register_retrieval_access_filter(provider) -> None:
    _retrieval.access_filter = provider


runtime_request_context = _retrieval.call_field("request_context", default_factory=lambda: ({}, {}))
filter_accessible_kb_ids = _retrieval.call_field(
    "access_filter", "Retrieval access policy is not registered"
)

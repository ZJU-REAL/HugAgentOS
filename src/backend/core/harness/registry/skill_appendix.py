"""Text an installed module appends to a skill's SKILL.md when the model reads it."""
from __future__ import annotations
import logging
from collections.abc import Callable
from typing import Optional
from core.harness.registry._slot import CollectionState

logger = logging.getLogger(__name__)
SkillAppendixProvider = Callable[[str, str, str], Optional[str]]

_state = CollectionState(providers=list)
skill_appendix_providers = _state.accessor()


def register_skill_appendix_provider(fn: SkillAppendixProvider) -> None:
    if fn not in _state.providers:
        _state.providers.append(fn)


def has_skill_appendix_providers() -> bool:
    return bool(_state.providers)


def skill_appendix(skill_id: str, user_question: str, user_id: str) -> list[str]:
    texts: list[str] = []
    for provider in tuple(_state.providers):
        try:
            text = provider(skill_id, user_question, user_id)
        except Exception:  # noqa: BLE001
            logger.warning("skill appendix provider failed for %s", skill_id, exc_info=True)
            continue
        if text and str(text).strip():
            texts.append(str(text))
    return texts

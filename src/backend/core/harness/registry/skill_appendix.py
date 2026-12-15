"""Text an installed module appends to a skill's SKILL.md when the model reads it.

The case library registers a provider that returns related positive and negative
cases for the skill and the user's current question. Core calls the providers from the
skill-reading tool; with none registered the tool's output is unchanged.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

logger = logging.getLogger(__name__)

#: (skill_id, user_question, user_id) -> text to append, or None for nothing.
SkillAppendixProvider = Callable[[str, str, str], Optional[str]]


@dataclass
class SkillAppendixProviders:
    providers: list[SkillAppendixProvider] = field(default_factory=list)


@lru_cache(maxsize=1)
def skill_appendix_providers() -> SkillAppendixProviders:
    return SkillAppendixProviders()


def register_skill_appendix_provider(fn: SkillAppendixProvider) -> None:
    """Register once from a module's ``setup()``; repeated registration is ignored."""
    providers = skill_appendix_providers().providers
    if fn not in providers:
        providers.append(fn)


def has_skill_appendix_providers() -> bool:
    return bool(skill_appendix_providers().providers)


def skill_appendix(skill_id: str, user_question: str, user_id: str) -> list[str]:
    """Collect every provider's text. Runs synchronously: call it off the event loop.

    A failing provider is logged and skipped; reading SKILL.md must not fail because of it.
    """
    texts: list[str] = []
    for provider in tuple(skill_appendix_providers().providers):
        try:
            text = provider(skill_id, user_question, user_id)
        except Exception:  # noqa: BLE001
            logger.warning("skill appendix provider failed for %s", skill_id, exc_info=True)
            continue
        if text and str(text).strip():
            texts.append(str(text))
    return texts

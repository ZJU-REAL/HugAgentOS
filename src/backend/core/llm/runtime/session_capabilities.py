"""Chat-sticky capabilities explicitly loaded by the user.

Personal Capability Center switches control initial assembly. Once a user
explicitly loads a skill or connector in a chat, this module keeps that exact
capability expanded on later turns without changing the saved switch. Hard
availability (admin state, dependency readiness and ownership) is revalidated
on every restore.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

_ACTIVATED_SKILLS_KEY = "activated_skill_ids"
_ACTIVATED_MCPS_KEY = "activated_mcp_ids"


def _clean(values: Optional[Sequence[str]]) -> List[str]:
    return list(
        dict.fromkeys(
            str(value).strip()
            for value in (values or [])
            if isinstance(value, str) and value.strip()
        )
    )


@dataclass
class SessionActivatedCapabilities:
    skill_ids: List[str] = field(default_factory=list)
    mcp_ids: List[str] = field(default_factory=list)


def record_session_capability_activation(
    chat_id: Optional[str],
    *,
    skill_ids: Optional[Sequence[str]] = None,
    mcp_ids: Optional[Sequence[str]] = None,
) -> None:
    """Persist exact direct skill/connector selections for this chat."""
    skills = _clean(skill_ids)
    mcps = _clean(mcp_ids)
    if not chat_id or not skills and not mcps:
        return
    try:
        from core.db.engine import SessionLocal
        from core.db.json_merge import merge_json
        from core.db.models import ChatSession

        with SessionLocal() as db:
            where = ChatSession.chat_id == chat_id
            row = db.query(ChatSession.extra_data).filter(where).with_for_update().first()
            if row is None:
                return
            data = dict(row.extra_data or {})
            current_skills = _clean(data.get(_ACTIVATED_SKILLS_KEY))
            current_mcps = _clean(data.get(_ACTIVATED_MCPS_KEY))
            next_skills = list(dict.fromkeys([*current_skills, *skills]))
            next_mcps = list(dict.fromkeys([*current_mcps, *mcps]))
            if next_skills == current_skills and next_mcps == current_mcps:
                return
            merge_json(db, ChatSession.extra_data, where, {
                _ACTIVATED_SKILLS_KEY: next_skills, _ACTIVATED_MCPS_KEY: next_mcps,
            })
            db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[session-capabilities] activation persist failed: %s", exc)


def resolve_session_activated_capabilities(
    *,
    user_id: str,
    chat_id: Optional[str],
    load_extra_data: Optional[Callable[[], Dict[str, Any]]] = None,
) -> SessionActivatedCapabilities:
    """Restore sticky direct capabilities after rechecking all hard gates.

    ``load_extra_data`` returns the chat's ``ChatSession.extra_data`` from the
    caller's per-turn read; without it the row is read here. A failed read
    restores nothing, either way.
    """
    result = SessionActivatedCapabilities()
    if not user_id or not chat_id:
        return result
    try:
        from core.capabilities.catalog.resolver import resolve_explicit_runtime_capabilities
        from core.db.engine import SessionLocal

        if load_extra_data is not None:
            data = load_extra_data()
        else:
            from core.db.repository.chat import read_chat_extra_data

            data = read_chat_extra_data(chat_id)
        requested_skills = _clean((data or {}).get(_ACTIVATED_SKILLS_KEY))
        requested_mcps = _clean((data or {}).get(_ACTIVATED_MCPS_KEY))
        if not requested_skills and not requested_mcps:
            return result
        with SessionLocal() as db:
            skills, mcps, unavailable_skills, unavailable_mcps = (
                resolve_explicit_runtime_capabilities(
                    db,
                    user_id,
                    skill_ids=requested_skills,
                    mcp_ids=requested_mcps,
                )
            )
            result.skill_ids = skills
            result.mcp_ids = mcps
            if unavailable_skills or unavailable_mcps:
                logger.info(
                    "[session-capabilities] sticky capability unavailable "
                    "chat=%s skills=%s mcps=%s",
                    chat_id,
                    unavailable_skills,
                    unavailable_mcps,
                )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[session-capabilities] activation restore failed: %s", exc)
    return result


__all__ = [
    "SessionActivatedCapabilities",
    "record_session_capability_activation",
    "resolve_session_activated_capabilities",
]

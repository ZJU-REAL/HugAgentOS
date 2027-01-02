"""Database backend for admin-managed skills stored in PostgreSQL."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.capabilities.constants import SKILL_MD_NAME
from core.capabilities.skills.backends.protocol import SkillFileInfo
from core.capabilities.skills.skill_spec import prompt_description
from core.foundation.db import engine
from core.foundation.db.models import AdminSkill
from core.foundation.db.revisions import capability_revision

_DB_SENTINEL = Path("/db/admin_skills")
_MCP_SERVERS_LINE = re.compile(r"(?m)^(?:mcp_servers|mcp-server-ids):\s*(.+?)\s*$")


def _mcp_server_ids(text: str) -> List[str]:
    match = _MCP_SERVERS_LINE.search(text)
    return list(dict.fromkeys(match.group(1).replace(",", " ").split())) if match else []


# {digest of SKILL.md: (prompt description, bound connector ids)} for the last listing.
_parsed: Dict[bytes, Tuple[Optional[str], List[str]]] = {}


def _parse(texts: List[str]) -> List[Tuple[Optional[str], List[str]]]:
    """Parse each text once for as long as some skill keeps it.

    Every capability write makes each process list the skills again, through a new
    backend. Keeping exactly what was listed last works for any number of skills; a
    bounded LRU smaller than the list would miss on every one of them.
    """
    global _parsed
    keys = [hashlib.sha256(text.encode("utf-8")).digest() for text in texts]
    known = _parsed
    _parsed = parsed = {
        key: known[key] if key in known else (prompt_description(text), _mcp_server_ids(text))
        for key, text in zip(keys, texts)
    }
    return [parsed[key] for key in keys]


class DatabaseBackend:
    """Loads admin skills from PostgreSQL using short-lived sessions per call."""

    def __init__(self, priority: int = 75):
        self._priority = priority

    @property
    def source_name(self) -> str:
        return "admin"

    @property
    def priority(self) -> int:
        return self._priority

    def change_token(self) -> Optional[str]:
        return capability_revision.current_revision()

    def list_skill_files(self) -> List[SkillFileInfo]:
        with engine.SessionLocal() as db:
            rows = (
                db.query(
                    AdminSkill.skill_id, AdminSkill.display_name, AdminSkill.description,
                    AdminSkill.version, AdminSkill.tags, AdminSkill.allowed_tools,
                    AdminSkill.owner_user_id, AdminSkill.skill_content,
                )
                .filter(AdminSkill.dep_status == "ready")
                .order_by(AdminSkill.skill_id)
                .all()
            )
        parsed = _parse([row.skill_content or "" for row in rows])
        return [self._info(row, *fields) for row, fields in zip(rows, parsed)]

    def _info(self, row, description: Optional[str], mcp_server_ids: List[str]) -> SkillFileInfo:
        return SkillFileInfo(
            skill_id=row.skill_id,
            file_path=_DB_SENTINEL / row.skill_id / SKILL_MD_NAME,
            source_name=self.source_name,
            priority=self._priority,
            metadata={
                "id": row.skill_id,
                "name": row.display_name or row.skill_id,
                "description": row.description or "",
                "version": row.version or "1.0.0",
                "tags": list(row.tags or []),
                "allowed_tools": list(row.allowed_tools or []),
                "mcp_server_ids": mcp_server_ids,
                "prompt_description": description,
                "owner_user_id": row.owner_user_id or None,
            },
            is_database=True,
        )

    def read_snapshot(self, skill_id: str) -> tuple[str, dict, str | None]:
        with engine.SessionLocal() as db:
            row = (
                db.query(AdminSkill.skill_content, AdminSkill.extra_files, AdminSkill.owner_user_id)
                .filter(AdminSkill.skill_id == skill_id, AdminSkill.dep_status == "ready")
                .first()
            )
        if row is None:
            raise FileNotFoundError(f"Ready skill not found: {skill_id}")
        return str(row.skill_content or ""), dict(row.extra_files or {}), row.owner_user_id or None

    def read_skill_file(self, skill_id: str) -> str:
        content = _column(AdminSkill.skill_content, skill_id)
        if content is None:
            raise FileNotFoundError(f"Admin skill not found in DB: {skill_id}")
        return str(content)

    def get_extra_files(self, skill_id: str) -> dict:
        return dict(_column(AdminSkill.extra_files, skill_id) or {})


def _column(column, skill_id: str):
    with engine.SessionLocal() as db:
        return db.query(column).filter(AdminSkill.skill_id == skill_id).scalar()

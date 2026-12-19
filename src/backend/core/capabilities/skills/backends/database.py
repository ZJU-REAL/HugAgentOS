"""Database backend for admin-managed skills stored in PostgreSQL."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional

from core.capabilities.constants import SKILL_MD_NAME
from core.capabilities.skills.backends.protocol import SkillFileInfo

_DB_SENTINEL = Path("/db/admin_skills")


def _mcp_server_ids_from_header(header: str) -> list[str]:
    match = re.search(r"(?m)^(?:mcp_servers|mcp-server-ids):\s*(.+?)\s*$", header or "")
    if not match:
        return []
    return list(dict.fromkeys(item.strip() for item in match.group(1).replace(",", " ").split() if item.strip()))


def prompt_description(content: str) -> Optional[str]:
    from core.capabilities.skills.runtime_loader import parse_runtime_skill

    parsed = parse_runtime_skill(content)
    return parsed[1] if parsed else None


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
        from core.db.capability_revision import current_revision

        return current_revision()

    def _get_session_and_model(self):
        from core.db.engine import SessionLocal
        from core.db.models import AdminSkill

        return SessionLocal, AdminSkill

    def _run_db(self, fn):
        SessionLocal, AdminSkill = self._get_session_and_model()
        db = SessionLocal()
        try:
            return fn(db, AdminSkill)
        finally:
            db.close()

    def list_skill_files(self) -> List[SkillFileInfo]:
        def _query(db, AdminSkill):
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
            return [
                SkillFileInfo(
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
                        "mcp_server_ids": _mcp_server_ids_from_header(row.skill_content or ""),
                        "prompt_description": prompt_description(row.skill_content or ""),
                        "owner_user_id": row.owner_user_id or None,
                    },
                    is_database=True,
                )
                for row in rows
            ]

        return self._run_db(_query)

    def read_snapshot(self, skill_id: str) -> tuple[str, dict, str | None]:
        def _query(db, AdminSkill):
            row = (
                db.query(AdminSkill.skill_content, AdminSkill.extra_files, AdminSkill.owner_user_id)
                .filter(AdminSkill.skill_id == skill_id, AdminSkill.dep_status == "ready")
                .first()
            )
            if row is None:
                raise FileNotFoundError(f"Ready skill not found: {skill_id}")
            return str(row.skill_content or ""), dict(row.extra_files or {}), row.owner_user_id or None

        return self._run_db(_query)

    def read_skill_file(self, skill_id: str) -> str:
        def _query(db, AdminSkill):
            content = db.query(AdminSkill.skill_content).filter(AdminSkill.skill_id == skill_id).scalar()
            if content is None:
                raise FileNotFoundError(f"Admin skill not found in DB: {skill_id}")
            return str(content)

        return self._run_db(_query)

    def get_extra_files(self, skill_id: str) -> dict:
        def _query(db, AdminSkill):
            extra = db.query(AdminSkill.extra_files).filter(AdminSkill.skill_id == skill_id).scalar()
            return dict(extra) if extra else {}

        return self._run_db(_query)

    def exists(self, skill_id: str) -> bool:
        return self._run_db(lambda db, M: db.query(M).filter(M.skill_id == skill_id).count() > 0)

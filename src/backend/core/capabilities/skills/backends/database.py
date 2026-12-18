"""Database backend for admin-managed skills stored in PostgreSQL."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional


from core.capabilities.skills.backends.protocol import SkillFileInfo
from core.capabilities.constants import SKILL_MD_NAME

# Sentinel path used when skill content comes from DB (never actually read)
_DB_SENTINEL = Path("/db/admin_skills")


def _mcp_server_ids_from_header(header: str) -> list[str]:
    """Parse the scalar MCP binding from a bounded SKILL.md frontmatter prefix."""
    match = re.search(r"(?m)^(?:mcp_servers|mcp-server-ids):\s*(.+?)\s*$", header or "")
    if not match:
        return []
    return list(
        dict.fromkeys(
            item.strip() for item in match.group(1).replace(",", " ").split() if item.strip()
        )
    )


def prompt_description(content: str) -> Optional[str]:
    """The frontmatter description a skill is listed with, or None if it has none."""
    from core.capabilities.skills.runtime_loader import parse_runtime_skill

    parsed = parse_runtime_skill(content)
    return parsed[1] if parsed else None


class DatabaseBackend:
    """Loads admin skills from PostgreSQL instead of the filesystem.

    Session lifecycle: each method opens and closes its own session to avoid
    holding connections across the global loader's lifetime (which is not
    compatible with FastAPI's dependency-injected sessions).
    """

    def __init__(self, priority: int = 75):
        self._priority = priority

    @property
    def source_name(self) -> str:
        return "admin"

    @property
    def priority(self) -> int:
        return self._priority

    def change_token(self) -> Optional[str]:
        """The cross-worker capability revision: every ORM write to a skill moves it.

        Read at most once a second per process (``current_revision``), instead of
        a COUNT/MAX query on every lookup.
        """
        from core.db.capability_revision import current_revision

        return current_revision()

    def _get_session_and_model(self):
        """Lazily import DB session and model to avoid startup-time DB connection."""
        from core.db.engine import SessionLocal
        from core.db.models import AdminSkill

        return SessionLocal, AdminSkill

    def list_skill_files(self) -> List[SkillFileInfo]:
        """List installed, dependency-ready DB skills without hydrating content.

        Includes user-private skills (owner_user_id non-null) — the loader is a global
        singleton and must be able to resolve / materialize / register all skills by id.
        Owner isolation is done on the user side (catalog only injects one's own private
        items) and the request side (agent_factory's _filter_skill_ids_for_user drops
        unauthorized ids), not here; otherwise private skills wouldn't exist in _skill_map
        at all → skipped at registration, calls fail.
        """
        SessionLocal, AdminSkill = self._get_session_and_model()
        db = SessionLocal()
        try:
            # Deterministic ordering: without ORDER BY, Postgres row order can drift, and
            # if downstream assembles the prompt in that order it busts the LLM prefix cache.
            # SKILL.md text is small and carries the prompt description and the legacy
            # mcp_servers binding; extra_files (the attachments) are never read here.
            rows = (
                db.query(
                    AdminSkill.skill_id,
                    AdminSkill.display_name,
                    AdminSkill.description,
                    AdminSkill.version,
                    AdminSkill.tags,
                    AdminSkill.allowed_tools,
                    AdminSkill.owner_user_id,
                    AdminSkill.skill_content,
                )
                .filter(AdminSkill.dep_status == "ready")
                .order_by(AdminSkill.skill_id)
                .all()
            )
            result = []
            for row in rows:
                result.append(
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
                            # What the system prompt lists: the SKILL.md frontmatter
                            # description, which an admin label column may differ from.
                            "prompt_description": prompt_description(row.skill_content or ""),
                            # Decides where the skill's files are materialized:
                            # a private skill goes to its owner's dir, which is
                            # the only sandbox that gets it mounted.
                            "owner_user_id": row.owner_user_id or None,
                        },
                        is_database=True,
                    )
                )
            return result
        finally:
            db.close()

    def read_snapshot(self, skill_id: str) -> tuple[str, dict, str | None]:
        """Read one current, dependency-ready DB revision in one statement."""
        SessionLocal, AdminSkill = self._get_session_and_model()
        with SessionLocal() as db:
            row = (
                db.query(AdminSkill.skill_content, AdminSkill.extra_files, AdminSkill.owner_user_id)
                .filter(AdminSkill.skill_id == skill_id, AdminSkill.dep_status == "ready")
                .first()
            )
            if row is None:
                raise FileNotFoundError(f"Ready skill not found: {skill_id}")
            return str(row.skill_content or ""), dict(row.extra_files or {}), row.owner_user_id or None

    def read_skill_file(self, skill_id: str) -> str:
        """Read raw SKILL.md content from DB."""
        SessionLocal, AdminSkill = self._get_session_and_model()
        db = SessionLocal()
        try:
            content = (
                db.query(AdminSkill.skill_content).filter(AdminSkill.skill_id == skill_id).scalar()
            )
            if content is None:
                raise FileNotFoundError(f"Admin skill not found in DB: {skill_id}")
            return str(content)
        finally:
            db.close()

    def get_extra_files(self, skill_id: str) -> dict:
        """Return {filename: content} or empty dict for a skill's extra files."""
        SessionLocal, AdminSkill = self._get_session_and_model()
        db = SessionLocal()
        try:
            extra_files = (
                db.query(AdminSkill.extra_files).filter(AdminSkill.skill_id == skill_id).scalar()
            )
            if not extra_files:
                return {}
            return dict(extra_files)
        finally:
            db.close()

    def exists(self, skill_id: str) -> bool:
        """Check if an admin skill exists in the database."""
        SessionLocal, AdminSkill = self._get_session_and_model()
        db = SessionLocal()
        try:
            count = db.query(AdminSkill).filter(AdminSkill.skill_id == skill_id).count()
            return count > 0
        finally:
            db.close()

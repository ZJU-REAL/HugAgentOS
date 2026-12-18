"""A skill loader that serves one run's draft skills over the process-wide loader.

Returned by ``get_skill_loader()`` while ``core.harness.run_overrides`` carries skill
drafts. Overridden ids resolve to the draft: metadata, full spec, extra files, and a
directory materialized under a private temp dir (never the shared published tree), so
other runs keep reading the live skill. Every other id and attribute goes to the base
loader unchanged.
"""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.capabilities.skills.registry import (
    AgentSkillMetadata,
    AgentSkillSpec,
    _load_skill_from_str,
    load_skill_metadata_from_str,
)

logger = logging.getLogger(__name__)

DRAFT_VERSION = "draft"


class OverrideSkillLoader:
    def __init__(self, base: Any, drafts: Dict[str, Any]) -> None:
        self._base = base
        self._drafts = dict(drafts)
        self._root: Optional[Path] = None
        self._lock = threading.Lock()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)

    # ── Draft resolution ────────────────────────────────────────────────

    def is_draft(self, skill_id: str) -> bool:
        return skill_id in self._drafts

    def draft_files(self, skill_id: str) -> Dict[str, Any]:
        draft = self._drafts[skill_id]
        return dict(getattr(draft, "extra_files", None) or {})

    def draft_content(self, skill_id: str) -> str:
        return str(getattr(self._drafts[skill_id], "skill_content", "") or "")

    def draft_dir(self, skill_id: str) -> str:
        """Write the draft once per run to a private directory and return it."""
        from core.capabilities.skills.publication import decode_files, safe_relative, safe_skill_id

        safe_skill_id(skill_id)
        with self._lock:
            if self._root is None:
                self._root = Path(tempfile.mkdtemp(prefix="hug-skill-draft-"))
            target = self._root / skill_id
            if not (target / "SKILL.md").exists():
                # A private one-run tree: plain writes, no publication staging or swap.
                files = decode_files(self.draft_content(skill_id), self.draft_files(skill_id))
                for name, data in files.items():
                    path = target / safe_relative(name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
        return str(target)

    def cleanup(self) -> None:
        with self._lock:
            root, self._root = self._root, None
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)

    # ── Loader surface ──────────────────────────────────────────────────

    def load_all_metadata(self) -> Dict[str, AgentSkillMetadata]:
        merged = dict(self._base.load_all_metadata() or {})
        for skill_id in self._drafts:
            try:
                meta = load_skill_metadata_from_str(self.draft_content(skill_id), skill_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("draft skill %s has invalid frontmatter: %s", skill_id, exc)
                continue
            previous = merged.get(skill_id)
            merged[skill_id] = AgentSkillMetadata(
                id=skill_id,
                name=meta.name,
                description=meta.description,
                version=DRAFT_VERSION,
                tags=meta.tags,
                allowed_tools=meta.allowed_tools,
                mcp_server_ids=meta.mcp_server_ids,
                skill_path=(previous.skill_path if previous else f"draft:{skill_id}"),
            )
        return merged

    def load_skill_full(self, skill_id: str) -> Optional[AgentSkillSpec]:
        if skill_id not in self._drafts:
            return self._base.load_skill_full(skill_id)
        try:
            spec = _load_skill_from_str(self.draft_content(skill_id), skill_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("draft skill %s cannot be parsed: %s", skill_id, exc)
            return None
        files = self.draft_files(skill_id)
        from core.capabilities.skills import script_discovery
        from core.capabilities.skills.registry import parse_scripts_json

        scripts: List[Dict] = []
        if files.get("_scripts.json"):
            try:
                scripts = parse_scripts_json(files["_scripts.json"])
            except Exception:  # noqa: BLE001
                scripts = []
        if not scripts:
            scripts = script_discovery.auto_detect_scripts(files, _DraftInfo()) or []
        return AgentSkillSpec(
            id=skill_id,
            name=spec.name,
            description=spec.description,
            version=DRAFT_VERSION,
            instructions=spec.instructions,
            inputs=spec.inputs,
            outputs=spec.outputs,
            tags=spec.tags,
            allowed_tools=spec.allowed_tools,
            mcp_server_ids=spec.mcp_server_ids,
            extra_files=sorted(files),
            base_dir=self.draft_dir(skill_id),
            examples=spec.examples,
            executable_scripts=scripts,
            skill_path=f"draft:{skill_id}",
        )

    def get_extra_files(self, skill_id: str) -> Dict[str, str]:
        if skill_id in self._drafts:
            return self.draft_files(skill_id)
        return self._base.get_extra_files(skill_id)

    def get_skill_dir(self, skill_id: str) -> Optional[str]:
        if skill_id in self._drafts:
            return self.draft_dir(skill_id)
        return self._base.get_skill_dir(skill_id)

    def get_skill_base_dir(self, skill_id: str) -> Optional[str]:
        if skill_id in self._drafts:
            return self.draft_dir(skill_id)
        return self._base.get_skill_base_dir(skill_id)

    def get_skill_source(self, skill_id: str) -> Optional[str]:
        return self._base.get_skill_source(skill_id) or ("admin" if skill_id in self._drafts else None)

    def get_skill_owner(self, skill_id: str) -> Optional[str]:
        return self._base.get_skill_owner(skill_id)

    def register_skills_to_toolkit(self, toolkit, skill_ids: Optional[List[str]] = None) -> int:
        from core.capabilities.skills.runtime_loader import RuntimeNamedSkillLoader

        metadata = self.load_all_metadata()
        count = 0
        for sid in skill_ids if skill_ids is not None else list(metadata):
            if sid not in metadata:
                continue
            try:
                skill_dir = self.get_skill_dir(sid)
                if skill_dir is None:
                    continue
                toolkit.skill_loaders.append(
                    RuntimeNamedSkillLoader(skill_dir, sid, getattr(self._base, "capability_run", None))
                )
                count += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to register skill '%s': %s", sid, exc)
        return count


class _DraftInfo:
    """Stands in for a backend SkillFileInfo: a draft is never a filesystem skill."""

    is_database = True
    content = ""


def draft_file_text(skill_id: str, rel_path: str) -> Optional[str]:
    """Text of a draft skill file for the current run, or None when not overridden."""
    from core.capabilities.skills.binary_files import is_binary_value
    from core.harness.run_overrides import skill_override

    draft = skill_override(skill_id)
    if draft is None:
        return None
    rel = rel_path.replace(os.sep, "/").lstrip("/")
    if rel == "SKILL.md":
        return str(getattr(draft, "skill_content", "") or "")
    value = (getattr(draft, "extra_files", None) or {}).get(rel)
    if value is None or is_binary_value(value):
        return None
    return str(value)

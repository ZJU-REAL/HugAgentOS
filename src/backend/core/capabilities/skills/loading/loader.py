"""Load skills from several sources, resolving conflicts by source priority."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any, Dict, List, Optional

from core.capabilities.constants import SKILL_MD_NAME, SKILL_SCRIPTS_NAME
from core.capabilities.manifest_protocol import skill_content_hash
from core.capabilities.skills.backends import (
    CompositeBackend,
    DatabaseBackend,
    FilesystemBackend,
    SkillFileInfo,
)
from core.capabilities.skills.binary_files import decode_binary, is_binary_value
from core.capabilities.skills.loading.script_discovery import executable_scripts
from core.capabilities.skills.loading.toolkit_loader import RuntimeNamedSkillLoader
from core.capabilities.skills.skill_spec import (
    AgentSkillMetadata,
    AgentSkillSpec,
    load_skill_from_file,
    load_skill_from_str,
    load_skill_metadata_from_file,
    prompt_description,
)
from core.capabilities.skills.store import read as store_read
from core.capabilities.skills.store.local import materialize_skill
from core.capabilities.skills.store.sources import builtin_root
from core.foundation.harness.registry import run_capabilities
from core.foundation.harness.registry.host_runtime import local_publication
from core.foundation.infra.failures import record_best_effort_failure

logger = logging.getLogger(__name__)

_METADATA_COLUMNS = (
    "id",
    "name",
    "description",
    "version",
    "tags",
    "allowed_tools",
    "mcp_server_ids",
)


def _create_default_backend() -> CompositeBackend:
    """The shipped skills, then the database, then (on a desktop) its capability store."""
    backends = [FilesystemBackend(builtin_root(), "built-in", 0), DatabaseBackend()]
    if not run_capabilities.has_run_capabilities():
        return CompositeBackend(backends)
    publication = local_publication()
    backends += [publication.skill_backend(), publication.skill_backend(local=True)]
    return CompositeBackend(
        backends,
        merge=lambda groups, backend_hash: local_publication().merge_skill_infos(
            groups, backend_hash=backend_hash
        ),
    )


def _bound_skill_id(skill_info: SkillFileInfo, declared_id: str) -> str:
    # Capability names come from the resolved view, independently of the file's
    # original frontmatter. Ordinary source files keep their existing ID rules.
    if skill_info.source_name == "prepared" or (skill_info.origin or {}).get("install_id"):
        return skill_info.skill_id
    return declared_id


def _metadata(skill_info: SkillFileInfo) -> AgentSkillMetadata:
    if skill_info.is_database:
        fields = {f: skill_info.metadata[f] for f in _METADATA_COLUMNS}
        metadata = AgentSkillMetadata(**fields)
    else:
        metadata = load_skill_metadata_from_file(skill_info.file_path)
    return replace(
        metadata,
        id=_bound_skill_id(skill_info, metadata.id),
        skill_path=f"{skill_info.source_name}:{skill_info.file_path}",
    )


class MultiSourceSkillLoader:
    """The skills of every source: listed, parsed, and turned into a directory to read."""

    capability_run: Any = None

    def __init__(self, backend: Optional[CompositeBackend] = None):
        self._backend = backend if backend is not None else _create_default_backend()
        self._token: Any = None
        self._metadata: Optional[Dict[str, AgentSkillMetadata]] = None
        self._prompt_descriptions: Dict[str, Optional[str]] = {}

    def load_all_metadata(self) -> Dict[str, AgentSkillMetadata]:
        """Metadata by skill id, parsed again only when a source changed."""
        token = self._backend.change_token()
        if self._metadata is not None:
            if token == self._token:
                return self._metadata
            logger.info("Skill source changed; refreshing skill loader cache")
        metadata_map: Dict[str, AgentSkillMetadata] = {}
        for skill_info in self._backend.list_skill_files():
            try:
                metadata = _metadata(skill_info)
                metadata_map[metadata.id] = metadata
            except Exception as e:
                logger.warning("Failed to load skill metadata from %s: %s", skill_info.file_path, e)
        self._prompt_descriptions = {}
        self._metadata, self._token = metadata_map, token
        return metadata_map

    def prompt_description(self, skill_id: str) -> Optional[str]:
        """What the system prompt says of a skill; a file's is read once until a source changes."""
        known = self._prompt_descriptions
        if skill_id in known:
            return known[skill_id]
        info = self._backend.get_skill_info(skill_id)
        if info is None:
            return None
        if info.is_database:
            return info.metadata["prompt_description"]
        try:
            known[skill_id] = prompt_description(info.file_path.read_text(encoding="utf-8"))
        except OSError:
            return None
        return known[skill_id]

    def load_skill_full(self, skill_id: str) -> Optional[AgentSkillSpec]:
        if skill_id not in self.load_all_metadata():
            return None
        skill_info = self._backend.get_skill_info(skill_id)
        if skill_info is None:
            return None
        try:
            if skill_info.is_database:
                spec = load_skill_from_str(
                    self._backend.read_skill_file(skill_id), skill_info.skill_id
                )
            else:
                spec = load_skill_from_file(skill_info.file_path)
            files = self._declared_files(skill_info)
            skill_dir = None if skill_info.is_database else skill_info.file_path.parent
            base_dir = str(skill_dir or "")
            if skill_info.is_database and files and run_capabilities.has_run_capabilities():
                base_dir = self.get_skill_dir(skill_id) or ""
            return replace(
                spec,
                id=_bound_skill_id(skill_info, spec.id),
                extra_files=sorted(files),
                base_dir=base_dir,
                executable_scripts=executable_scripts(skill_id, files, skill_dir),
                skill_path=f"{skill_info.source_name}:{skill_info.file_path}",
            )
        except Exception as e:
            logger.warning("Failed to load skill spec for %s: %s", skill_id, e)
            return None

    def _declared_files(self, skill_info: SkillFileInfo) -> Dict[str, str]:
        """The skill's other files by name; on a server a database skill's only carry
        ``_scripts.json``'s text, so reading a spec does not download the package."""
        skill_id = skill_info.skill_id
        try:
            if not skill_info.is_database or run_capabilities.has_run_capabilities():
                return self._backend.get_extra_files(skill_id)
            owner = skill_info.metadata["owner_user_id"]
            names = store_read.manifest(skill_id, owner) or {}
            files = {name: "" for name in names if name != SKILL_MD_NAME}
            if SKILL_SCRIPTS_NAME in files:
                files[SKILL_SCRIPTS_NAME] = store_read.read_text(
                    skill_id, SKILL_SCRIPTS_NAME, owner
                )
            return files
        except Exception as fallback_error:  # noqa: BLE001
            record_best_effort_failure(
                "core.capabilities.skills.loading.loader:load_skill_full", fallback_error
            )
            return {}

    def skill_info(self, skill_id: str) -> Optional[SkillFileInfo]:
        """Where a skill comes from and its metadata, or None when no source has it."""
        return self._backend.get_skill_info(skill_id)

    def read_skill_file(self, skill_id: str) -> str:
        """The skill's SKILL.md, unparsed."""
        return self._backend.read_skill_file(skill_id)

    def get_extra_files(self, skill_id: str) -> Dict[str, str]:
        return self._backend.get_extra_files(skill_id)

    def get_skill_owner(self, skill_id: str) -> Optional[str]:
        try:
            info = self._backend.get_skill_info(skill_id)
        except Exception:  # noqa: BLE001
            return None
        owner = info.metadata.get("owner_user_id") if info and info.metadata else None
        return str(owner) if owner else None

    def get_skill_source(self, skill_id: str) -> Optional[str]:
        skill_info = self._backend.get_skill_info(skill_id)
        return skill_info.source_name if skill_info else None

    def _publish_to_store(self, info: SkillFileInfo) -> str:
        """Write a database skill to the desktop's capability store; its folder there."""
        skill_id, meta = info.skill_id, info.metadata
        content, extra_files, owner = self._backend.read_snapshot(info)
        files: Dict[str, bytes | str] = {SKILL_MD_NAME: content}
        for filename, body in extra_files.items():
            files[filename] = decode_binary(body) if is_binary_value(body) else str(body)
        before_views = local_publication().view_generation()
        comp = local_publication().publish_local_skill(
            skill_id,
            files=files,
            content_hash=skill_content_hash(content, extra_files),
            owner_user_id=owner,
            source="plugin" if meta.get("source_plugin") else "local",
            source_plugin=meta.get("source_plugin"),
            display_name=str(meta.get("name") or skill_id),
            description=str(meta.get("description") or ""),
            version=str(meta.get("version") or ""),
            from_db=True,
        )
        if local_publication().view_generation() != before_views:
            local_publication().rebuild_views(owner)
            logger.info("Published skill '%s' to store revision %s", skill_id, comp.revision)
        return str(comp.path)

    def get_skill_dir(self, skill_id: str) -> Optional[str]:
        """A folder of this machine holding the skill's files, written first when needed."""
        skill_info = self._backend.get_skill_info(skill_id)
        if skill_info is None:
            return None
        if not skill_info.is_database:
            return str(skill_info.file_path.parent)
        if run_capabilities.has_run_capabilities():
            return self._publish_to_store(skill_info)
        return materialize_skill(skill_id)

    def register_skills_to_toolkit(self, toolkit, skill_ids: Optional[List[str]] = None) -> int:
        metadata = self.load_all_metadata()
        count = 0
        for sid in (skill_ids if skill_ids is not None else list(metadata.keys())):
            if sid not in metadata:
                continue
            try:
                skill_dir = self.get_skill_dir(sid)
                if skill_dir is None:
                    continue
                toolkit.skill_loaders.append(
                    RuntimeNamedSkillLoader(skill_dir, sid, self.capability_run)
                )
                count += 1
            except Exception as e:
                logger.warning("Failed to register skill '%s': %s", sid, e)
        return count

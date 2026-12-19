"""Load skills from several sources, resolving conflicts by source priority."""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from core.capabilities.constants import SKILL_MD_NAME
from core.capabilities.skills import script_discovery
from core.capabilities.skills.backends import CompositeBackend, DatabaseBackend, FilesystemBackend
from core.capabilities.skills.binary_files import decode_binary, is_binary_value
from core.capabilities.skills.config import get_enabled_skill_sources
from core.capabilities.skills.registry import (
    AgentSkillMetadata,
    AgentSkillSpec,
    _load_skill_from_file,
    _load_skill_from_str,
    _load_skill_metadata_from_file,
    load_skill_metadata_from_str,
    parse_scripts_json,
)
from core.harness.registry.local_publication import local_publication

logger = logging.getLogger(__name__)


class MultiSourceSkillLoader:
    """Loads skills from multiple sources with priority-based conflict resolution."""

    capability_run: Any = None

    def __init__(self, backend: Optional[CompositeBackend] = None):
        self._backend = backend if backend is not None else self._create_default_backend()
        self._metadata_cache: Optional[Dict[str, AgentSkillMetadata]] = None
        self._backend_change_token: Optional[Any] = self._get_backend_change_token()
        self._last_change_check_at = time.monotonic()

    @staticmethod
    def _create_default_backend() -> CompositeBackend:
        from core.harness.registry.run_capabilities import has_run_capabilities

        backends = []
        for src in get_enabled_skill_sources():
            if src.name == "admin":
                backends.append(DatabaseBackend(priority=src.priority))
            elif src.name == "cloud":
                backends.append(local_publication().skill_backend(priority=src.priority))
            else:
                backends.append(FilesystemBackend(root_dir=src.root_dir, source_name=src.name, priority=src.priority))
        if not has_run_capabilities():
            return CompositeBackend(backends)
        backends.append(local_publication().skill_backend(local=True))
        return CompositeBackend(
            backends,
            merge=lambda groups, backend_hash: local_publication().merge_skill_infos(groups, backend_hash=backend_hash),
        )

    def _get_backend_change_token(self) -> Optional[Any]:
        token_fn = getattr(self._backend, "change_token", None)
        return token_fn() if callable(token_fn) else None

    def _sync_backend_cache(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_change_check_at < 1.0:
            return
        current_token = self._get_backend_change_token()
        self._last_change_check_at = now
        if current_token == self._backend_change_token:
            return
        logger.info("Skill source changed; refreshing skill loader cache")
        self._metadata_cache = None
        self._backend_change_token = current_token

    def load_all_metadata(self) -> Dict[str, AgentSkillMetadata]:
        self._sync_backend_cache(force=True)
        if self._metadata_cache is not None:
            return self._metadata_cache
        metadata_map: Dict[str, AgentSkillMetadata] = {}
        for skill_info in self._backend.list_skill_files():
            try:
                if skill_info.metadata is not None:
                    item = skill_info.metadata
                    metadata = AgentSkillMetadata(
                        id=str(item.get("id") or skill_info.skill_id),
                        name=str(item.get("name") or skill_info.skill_id),
                        description=str(item.get("description") or ""),
                        version=str(item.get("version") or "1.0.0"),
                        tags=list(item.get("tags") or []),
                        allowed_tools=list(item.get("allowed_tools") or []),
                        mcp_server_ids=list(item.get("mcp_server_ids") or []),
                    )
                elif skill_info.content is not None:
                    metadata = load_skill_metadata_from_str(skill_info.content, skill_info.skill_id)
                else:
                    metadata = _load_skill_metadata_from_file(skill_info.file_path)
                meta = AgentSkillMetadata(
                    id=script_discovery.bound_skill_id(skill_info, metadata.id),
                    name=metadata.name, description=metadata.description, version=metadata.version,
                    tags=metadata.tags, allowed_tools=metadata.allowed_tools,
                    mcp_server_ids=metadata.mcp_server_ids,
                    skill_path=f"{skill_info.source_name}:{skill_info.file_path}",
                )
                metadata_map[meta.id] = meta
            except Exception as e:
                logger.warning("Failed to load skill metadata from %s: %s", skill_info.file_path, e)
        self._metadata_cache = metadata_map
        return metadata_map

    def load_skill_full(self, skill_id: str) -> Optional[AgentSkillSpec]:
        if skill_id not in self.load_all_metadata():
            return None
        skill_info = self._backend.get_skill_info(skill_id)
        if skill_info is None:
            return None
        try:
            from core.harness.registry.run_capabilities import has_run_capabilities

            if skill_info.is_database:
                spec = _load_skill_from_str(self._backend.read_skill_file(skill_id), skill_info.skill_id)
            elif skill_info.content is not None:
                spec = _load_skill_from_str(skill_info.content, skill_info.skill_id)
            else:
                spec = _load_skill_from_file(skill_info.file_path)

            ef: Dict[str, str] = {}
            try:
                if skill_info.is_database and not has_run_capabilities():
                    from core.capabilities.skills.store import read as store_read

                    owner = (skill_info.metadata or {}).get("owner_user_id")
                    manifest = store_read.manifest(skill_id, owner) or {}
                    ef = {name: "" for name in manifest if name != SKILL_MD_NAME}
                    if "_scripts.json" in ef:
                        ef["_scripts.json"] = store_read.read_text(skill_id, "_scripts.json", owner)
                else:
                    ef = self._backend.get_extra_files(skill_id)
            except Exception as fallback_error:  # noqa: BLE001
                from core.infra.failures import record_best_effort_failure
                record_best_effort_failure("core.capabilities.skills.loader:load_skill_full", fallback_error)

            extra_file_names = sorted(ef.keys())
            is_fs = not skill_info.is_database and skill_info.content is None
            if is_fs:
                base_dir = str(skill_info.file_path.parent)
            elif extra_file_names and has_run_capabilities():
                base_dir = self.get_skill_dir(skill_id) or ""
            else:
                base_dir = ""

            executable_scripts: List[Dict] = []
            scripts_json = ef.get("_scripts.json", "")
            if not scripts_json and is_fs:
                scripts_path = skill_info.file_path.parent / "_scripts.json"
                if scripts_path.is_file():
                    scripts_json = scripts_path.read_text(encoding="utf-8")
            if scripts_json:
                try:
                    executable_scripts = parse_scripts_json(scripts_json)
                except Exception as e:
                    logger.warning("Failed to parse _scripts.json for skill '%s': %s", skill_id, e)
            if not executable_scripts:
                auto_scripts = script_discovery.auto_detect_scripts(ef, skill_info)
                if auto_scripts:
                    executable_scripts = auto_scripts
                    logger.info("Auto-detected %d script(s) for skill '%s': %s", len(auto_scripts), skill_id, [s["name"] for s in auto_scripts])

            return AgentSkillSpec(
                id=script_discovery.bound_skill_id(skill_info, spec.id),
                name=spec.name, description=spec.description, version=spec.version,
                instructions=spec.instructions, inputs=spec.inputs, outputs=spec.outputs,
                tags=spec.tags, allowed_tools=spec.allowed_tools, mcp_server_ids=spec.mcp_server_ids,
                extra_files=extra_file_names, base_dir=base_dir, examples=spec.examples,
                executable_scripts=executable_scripts,
                skill_path=f"{skill_info.source_name}:{skill_info.file_path}",
            )
        except Exception as e:
            logger.warning("Failed to load skill spec for %s: %s", skill_id, e)
            return None

    def clear_cache(self):
        refresh_fn = getattr(self._backend, "refresh", None)
        if callable(refresh_fn):
            refresh_fn()
        self._metadata_cache = None
        self._backend_change_token = self._get_backend_change_token()
        self._last_change_check_at = time.monotonic()

    def get_extra_files(self, skill_id: str) -> Dict[str, str]:
        self._sync_backend_cache()
        return self._backend.get_extra_files(skill_id)

    def get_skill_owner(self, skill_id: str) -> Optional[str]:
        try:
            info = self._backend.get_skill_info(skill_id)
        except Exception:  # noqa: BLE001
            return None
        owner = info.metadata.get("owner_user_id") if info and info.metadata else None
        return str(owner) if owner else None

    def _publish_to_store(
        self, skill_id: str, content: str, extra_files: Dict[str, str], owner: Optional[str],
    ) -> str:
        from core.capabilities.manifest_protocol import skill_content_hash

        info = self._backend.get_skill_info(skill_id)
        meta = dict(info.metadata or {}) if info else {}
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
        skill_info = self._backend.get_skill_info(skill_id)
        if skill_info is None:
            return None
        if not skill_info.is_database and skill_info.content is None:
            return str(skill_info.file_path.parent)
        from core.harness.registry.run_capabilities import has_run_capabilities

        if has_run_capabilities():
            content, current_files, owner = self._backend.read_snapshot(skill_id)
            return self._publish_to_store(skill_id, content, current_files, owner)
        from core.capabilities.skills.store.local import materialize_skill

        return materialize_skill(skill_id)

    def register_skills_to_toolkit(self, toolkit, skill_ids: Optional[List[str]] = None) -> int:
        from core.capabilities.skills.runtime_loader import RuntimeNamedSkillLoader

        metadata = self.load_all_metadata()
        count = 0
        for sid in (skill_ids if skill_ids is not None else list(metadata.keys())):
            if sid not in metadata:
                continue
            try:
                skill_dir = self.get_skill_dir(sid)
                if skill_dir is None:
                    continue
                toolkit.skill_loaders.append(RuntimeNamedSkillLoader(skill_dir, sid, getattr(self, "capability_run", None)))
                count += 1
            except Exception as e:
                logger.warning("Failed to register skill '%s': %s", sid, e)
        return count

    def get_skill_source(self, skill_id: str) -> Optional[str]:
        self._sync_backend_cache()
        skill_info = self._backend.get_skill_info(skill_id)
        return skill_info.source_name if skill_info else None

"""Composite backend for merging multiple skill sources."""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.capabilities.skills.backends.protocol import SkillBackendProtocol, SkillFileInfo

MergeHook = Callable[
    [Dict[str, List[SkillFileInfo]], Callable[[SkillFileInfo], str]], Dict[str, SkillFileInfo]
]
_NO_SCOPE = object()
_UNBUILT = object()


class CompositeBackend:
    """Combines multiple skill backends into a change-token-cached id -> SkillFileInfo map."""

    def __init__(
        self,
        backends: List[SkillBackendProtocol],
        merge: Optional[MergeHook] = None,
        *,
        scope_user_id: Any = _NO_SCOPE,
    ):
        self._backends = backends
        self._merge = merge
        self._scope_user_id = scope_user_id
        self._build_lock = threading.Lock()
        self._skill_map: Dict[str, SkillFileInfo] = {}
        self._map_token: Any = _UNBUILT

    def change_token(self) -> Tuple[Tuple[str, Any], ...]:
        return tuple(
            (b.source_name, fn())
            for b in self._backends
            if callable(fn := getattr(b, "change_token", None))
        )

    @property
    def _map(self) -> Dict[str, SkillFileInfo]:
        token = self.change_token()
        if token == self._map_token:
            return self._skill_map
        with self._build_lock:
            if token != self._map_token:
                self._skill_map = self._build_map()
                self._map_token = token
            return self._skill_map

    def _build_map(self) -> Dict[str, SkillFileInfo]:
        if self._scope_user_id is not _NO_SCOPE:
            return self._select_visible(self._scope_user_id)
        return self._merge_skill_files()

    def refresh(self) -> None:
        self._map_token = _UNBUILT

    def _merge_by_priority(self, *, filter_user: Any = _NO_SCOPE) -> Dict[str, SkillFileInfo]:
        merged: Dict[str, SkillFileInfo] = {}
        for backend in sorted(self._backends, key=lambda b: b.priority):
            for info in backend.list_skill_files():
                if filter_user is not _NO_SCOPE:
                    owner = (info.metadata or {}).get("owner_user_id")
                    if owner and owner != filter_user:
                        continue
                prev = merged.get(info.skill_id)
                if prev is None or info.priority >= prev.priority:
                    merged[info.skill_id] = info
        return merged

    def _merge_skill_files(self) -> Dict[str, SkillFileInfo]:
        if self._merge is not None:
            groups: Dict[str, List[SkillFileInfo]] = {}
            for backend in self._backends:
                for info in backend.list_skill_files():
                    groups.setdefault(info.skill_id, []).append(info)
            return self._merge(groups, self.content_hash)
        return self._merge_by_priority()

    def _select_visible(self, user_id: str | None) -> Dict[str, SkillFileInfo]:
        return self._merge_by_priority(filter_user=user_id)

    def _owner_backend(self, source_name: str) -> Optional[SkillBackendProtocol]:
        return next((b for b in self._backends if b.source_name == source_name), None)

    def content_hash(self, info: SkillFileInfo) -> str:
        from core.capabilities.manifest_protocol import skill_content_hash

        if info.origin and info.origin.get("content_hash"):
            return str(info.origin["content_hash"])
        owner = self._owner_backend(info.source_name)
        if info.is_database:
            content = owner.read_skill_file(info.skill_id) if owner else ""
        elif info.content is not None:
            content = info.content
        else:
            content = info.file_path.read_text(encoding="utf-8")
        extra = owner.get_extra_files(info.skill_id) if owner is not None and hasattr(owner, "get_extra_files") else {}
        return skill_content_hash(content, extra)

    @property
    def source_name(self) -> str:
        return "composite"

    @property
    def priority(self) -> int:
        return 0

    def list_skill_files(self) -> List[SkillFileInfo]:
        return list(self._map.values())

    def scoped(self, user_id: str | None = None) -> "CompositeBackend":
        return CompositeBackend(self._backends, scope_user_id=user_id)

    def read_snapshot(self, skill_id: str) -> tuple[str, dict, str | None]:
        info = self.get_skill_info(skill_id)
        if info is None:
            raise FileNotFoundError(skill_id)
        backend = next(b for b in self._backends if b.source_name == info.source_name)
        reader = getattr(backend, "read_snapshot", None)
        if callable(reader):
            return reader(skill_id)
        return self.read_skill_file(skill_id), self.get_extra_files(skill_id), (info.metadata or {}).get("owner_user_id")

    def read_skill_file(self, skill_id: str) -> str:
        info = self._map.get(skill_id)
        if info is None:
            raise FileNotFoundError(f"Skill not found in any backend: {skill_id}")
        if info.is_database:
            owner = self._owner_backend(info.source_name)
            if owner is None:
                raise FileNotFoundError(f"Owning backend not found for DB skill: {skill_id}")
            return owner.read_skill_file(skill_id)
        return info.content if info.content is not None else info.file_path.read_text(encoding="utf-8")

    def exists(self, skill_id: str) -> bool:
        return skill_id in self._map

    def get_extra_files(self, skill_id: str) -> dict:
        info = self._map.get(skill_id)
        if info is None:
            return {}
        if info.source_name in ("cloud", "device-store") and not info.is_database:
            from core.capabilities.skills.backends.filesystem import FilesystemBackend

            path = info.file_path.parent
            return FilesystemBackend(path.parent, info.source_name).get_extra_files(path.name)
        owner = self._owner_backend(info.source_name)
        return owner.get_extra_files(skill_id) if owner is not None and hasattr(owner, "get_extra_files") else {}

    def get_skill_info(self, skill_id: str) -> SkillFileInfo | None:
        return self._map.get(skill_id)

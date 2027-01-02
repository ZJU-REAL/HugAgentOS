"""Merges several skill sources into one id -> SkillFileInfo map."""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.capabilities.manifest_protocol import skill_content_hash
from core.capabilities.skills.backends.filesystem import FilesystemBackend
from core.capabilities.skills.backends.protocol import SkillBackendProtocol, SkillFileInfo

MergeHook = Callable[
    [Dict[str, List[SkillFileInfo]], Callable[[SkillFileInfo], str]], Dict[str, SkillFileInfo]
]
_UNBUILT = object()


class CompositeBackend:
    """The merged map is rebuilt when a source's change token moves.

    The higher priority wins an id, unless ``merge`` (the desktop's rule) decides.
    """

    def __init__(
        self,
        backends: List[SkillBackendProtocol],
        merge: Optional[MergeHook] = None,
    ):
        self._backends = backends
        self._merge = merge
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
                self._skill_map = self._merge_skill_files()
                self._map_token = token
            return self._skill_map

    def _merge_skill_files(self) -> Dict[str, SkillFileInfo]:
        groups: Dict[str, List[SkillFileInfo]] = {}
        for backend in sorted(self._backends, key=lambda b: b.priority):
            for info in backend.list_skill_files():
                groups.setdefault(info.skill_id, []).append(info)
        if self._merge is not None:
            return self._merge(groups, self._content_hash)
        return {skill_id: infos[-1] for skill_id, infos in groups.items()}

    def _owner(self, info: SkillFileInfo) -> SkillBackendProtocol:
        return next(b for b in self._backends if b.source_name == info.source_name)

    def _text(self, info: SkillFileInfo) -> str:
        if info.is_database:
            return self._owner(info).read_skill_file(info.skill_id)
        return info.file_path.read_text(encoding="utf-8")

    def _extra_files(self, info: SkillFileInfo) -> dict:
        if info.is_database:
            return self._owner(info).get_extra_files(info.skill_id)
        folder = info.file_path.parent
        return FilesystemBackend(folder.parent, info.source_name).get_extra_files(folder.name)

    def _content_hash(self, info: SkillFileInfo) -> str:
        if info.origin and info.origin.get("content_hash"):
            return str(info.origin["content_hash"])
        return skill_content_hash(self._text(info), self._extra_files(info))

    def list_skill_files(self) -> List[SkillFileInfo]:
        return list(self._map.values())

    def get_skill_info(self, skill_id: str) -> SkillFileInfo | None:
        return self._map.get(skill_id)

    def read_skill_file(self, skill_id: str) -> str:
        info = self._map.get(skill_id)
        if info is None:
            raise FileNotFoundError(f"Skill not found in any backend: {skill_id}")
        return self._text(info)

    def get_extra_files(self, skill_id: str) -> dict:
        info = self._map.get(skill_id)
        return self._extra_files(info) if info is not None else {}

    def read_snapshot(self, info: SkillFileInfo) -> tuple[str, dict, str | None]:
        """``(SKILL.md, extra files, owner)`` of a database skill, read in one query."""
        return self._owner(info).read_snapshot(info.skill_id)

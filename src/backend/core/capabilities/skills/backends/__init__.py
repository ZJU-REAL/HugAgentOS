"""Where skills come from: the shipped folder, the database, and on a desktop its own store.

Each backend lists its skills as ``SkillFileInfo``; ``composite.py`` merges them so that one
source answers for each id. Start with ``composite.py``. Parsing what a backend returns is
``skills/loading``; the desktop store's backend is ``features/desktop/skill_backend.py``.
"""

from core.capabilities.skills.backends.composite import CompositeBackend
from core.capabilities.skills.backends.database import DatabaseBackend
from core.capabilities.skills.backends.filesystem import FilesystemBackend
from core.capabilities.skills.backends.protocol import SkillBackendProtocol, SkillFileInfo

__all__ = [
    "SkillBackendProtocol",
    "SkillFileInfo",
    "FilesystemBackend",
    "CompositeBackend",
    "DatabaseBackend",
]

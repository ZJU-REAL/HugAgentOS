"""Which scripts of a skill may run: the ones it declares, else the ones it ships."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, List, Optional

from core.capabilities.constants import SKILL_SCRIPTS_NAME
from core.capabilities.skills.skill_spec import parse_scripts_json

logger = logging.getLogger(__name__)

_SCRIPT_LANGUAGES = {".py": "python", ".js": "javascript", ".sh": "bash", ".r": "r"}


def executable_scripts(
    skill_id: str, files: Dict[str, str], skill_dir: Optional[Path] = None
) -> List[Dict]:
    """The scripts ``_scripts.json`` declares, else whitelist entries for the script files
    among ``files`` ({name: text}), else for those directly in ``skill_dir``."""
    if declared := files.get(SKILL_SCRIPTS_NAME):
        try:
            if scripts := parse_scripts_json(declared):
                return scripts
        except Exception as e:
            logger.warning("Failed to parse _scripts.json for skill '%s': %s", skill_id, e)

    def is_script(name: str) -> bool:
        return not name.startswith("_") and Path(name).suffix.lower() in _SCRIPT_LANGUAGES

    names = [name for name in files if is_script(name)]
    if not names and skill_dir is not None:
        names = [p.name for p in skill_dir.iterdir() if p.is_file() and is_script(p.name)]
    if names:
        logger.info(
            "Auto-detected %d script(s) for skill '%s': %s", len(names), skill_id, sorted(names)
        )
    return [
        {"name": name, "language": _SCRIPT_LANGUAGES[Path(name).suffix.lower()], "timeout": 60}
        for name in sorted(names)
    ]

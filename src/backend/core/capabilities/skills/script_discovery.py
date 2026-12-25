"""Find the executable scripts a skill ships when it has no _scripts.json."""
from __future__ import annotations
from pathlib import Path
from typing import Dict, List
from core.capabilities.skills.backends import SkillFileInfo


_SCRIPT_LANGUAGES = {".py": "python", ".js": "javascript", ".sh": "bash", ".r": "r"}


def bound_skill_id(skill_info: SkillFileInfo, declared_id: str) -> str:
    # Capability names come from the resolved view, independently of the file's
    # original frontmatter. Ordinary source files keep their existing ID rules.
    if skill_info.source_name == "prepared" or (skill_info.origin or {}).get("install_id"):
        return skill_info.skill_id
    return declared_id


def auto_detect_scripts(
    extra_files: Dict[str, str],
    skill_info: "SkillFileInfo",
) -> List[Dict]:
    """Whitelist entries for the script files a skill ships without declaring them.

    Looks in ``extra_files``, then, for a filesystem skill, in the skill directory.
    """

    def is_script(name: str) -> bool:
        return not name.startswith("_") and Path(name).suffix.lower() in _SCRIPT_LANGUAGES

    candidates = [name for name in extra_files if is_script(name)]
    if not candidates and not skill_info.is_database and skill_info.content is None:
        skill_dir = skill_info.file_path.parent
        candidates = [p.name for p in skill_dir.iterdir() if p.is_file() and is_script(p.name)]
    return [
        {
            "name": name,
            "language": _SCRIPT_LANGUAGES[Path(name).suffix.lower()],
            "timeout": 60,
        }
        for name in sorted(candidates)
    ]

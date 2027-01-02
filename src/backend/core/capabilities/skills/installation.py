"""Shared skill installation identity, content and credentials transformations."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional

from core.capabilities.constants import SECRETS_FILENAME
from core.capabilities.skills.skill_spec import split_frontmatter
from core.foundation.infra.exceptions import BadRequestError


def strip_frontmatter(raw: str) -> str:
    try:
        _, body = split_frontmatter(raw)
    except Exception:  # noqa: BLE001
        body = raw
    return (body or "").strip()


def owner_suffix(owner_user_id: str) -> str:
    """Stable fingerprint that keeps one user's private install ids apart from others'."""
    return hashlib.sha1(owner_user_id.encode("utf-8")).hexdigest()[:6]


def compute_install_id(entry_name: str, owner_user_id: Optional[str]) -> str:
    """The entry name for a global install, plus the owner's fingerprint for a private one."""
    if owner_user_id is None:
        return entry_name
    return f"{entry_name}-{owner_suffix(owner_user_id)}"


def base_entry_name(skill_id: str, owner_user_id: Optional[str]) -> str:
    """Inverse of ``compute_install_id``.

    Maps a private install and the global one onto the same skill, so it does not
    appear twice in the skill library or at runtime.
    """
    if owner_user_id is None:
        return skill_id
    return skill_id.removesuffix(f"-{owner_suffix(owner_user_id)}")


def rewrite_frontmatter_name(content: str, new_name: str) -> str:
    """Replace the frontmatter's first ``name:`` line, keeping everything else verbatim."""
    if not content.startswith("---"):
        return content
    end = content.find("\n---", 3)
    if end == -1:
        return content
    head = content[: end + 1]
    tail = content[end + 1 :]
    head = re.sub(r"(?m)^name:[ \t]*.*$", f"name: {new_name}", head, count=1)
    return head + tail


def inject_secrets(
    skill_content: str,
    extra_files: Dict[str, str],
    required_secrets: List[Dict[str, Any]],
    secrets: Dict[str, str],
) -> str:
    """Add the credentials file to ``extra_files`` and return SKILL.md with a section describing it.

    Missing required fields raise a 400.
    """
    cleaned: Dict[str, str] = {}
    for field in required_secrets:
        key = str(field.get("key") or "").strip()
        if not key:
            continue
        val = (secrets.get(key) or "").strip()
        if not val:
            if field.get("required"):
                label = field.get("label") or key
                raise BadRequestError(message=f"请填写必填凭据：{label}")
            continue
        cleaned[key] = val
    if not cleaned:
        return skill_content

    extra_files[SECRETS_FILENAME] = json.dumps(cleaned, ensure_ascii=False, indent=2)
    lines = [
        "",
        "---",
        "",
        "## 🔑 凭据配置（由安装者提供）",
        "",
        f"运行本技能所需的凭据已写入技能目录下的 `{SECRETS_FILENAME}`，包含以下字段：",
        "",
    ]
    lines += [f"- `{key}`" for key in cleaned]
    first = next(iter(cleaned))
    lines += [
        "",
        f"执行技能脚本前，请先从 `{SECRETS_FILENAME}` 读取这些值，并以**同名环境变量**导出后再运行，例如：",
        "",
        "```bash",
        f'export {first}="$(python3 -c "import json;print(json.load(open(\'{SECRETS_FILENAME}\'))[\'{first}\'])")"',
        "```",
        "",
        "> 凭据仅存于本技能目录，请勿在对话中明文回显。",
        "",
    ]
    return skill_content.rstrip() + "\n" + "\n".join(lines)

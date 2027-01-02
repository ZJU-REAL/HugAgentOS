"""Agent skills registry (skill-creator aligned)."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import frontmatter as yaml_frontmatter
from yaml import YAMLError

logger = logging.getLogger(__name__)

_ID_RE = re.compile(r"^[a-z0-9_-]{1,63}$")


@dataclass(frozen=True)
class AgentSkillMetadata:
    id: str
    name: str
    description: str
    version: str
    tags: List[str] = field(default_factory=list)
    allowed_tools: List[str] = field(default_factory=list)
    mcp_server_ids: List[str] = field(default_factory=list)
    skill_path: str = ""


@dataclass(frozen=True)
class AgentSkillSpec:
    id: str
    name: str
    description: str
    version: str
    instructions: List[str] = field(default_factory=list)
    inputs: str = ""
    outputs: str = ""
    tags: List[str] = field(default_factory=list)
    allowed_tools: List[str] = field(default_factory=list)
    mcp_server_ids: List[str] = field(default_factory=list)
    extra_files: List[str] = field(default_factory=list)
    base_dir: str = ""
    examples: List[Dict[str, Any]] = field(default_factory=list)
    executable_scripts: List[Dict[str, Any]] = field(default_factory=list)
    skill_path: str = ""


class SkillSpecError(ValueError):
    pass


def _require_id(value: str) -> str:
    v = (value or "").strip()
    if not _ID_RE.match(v):
        raise SkillSpecError(f"invalid skill id: {v!r} (expect lowercase/digits/hyphen)")
    return v


def split_frontmatter(raw: str) -> Tuple[Dict[str, str], str]:
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.startswith("---\n"):
        raise SkillSpecError("SKILL.md missing YAML frontmatter")
    end_idx = text.find("\n---\n", 4)
    if end_idx < 0:
        raise SkillSpecError("SKILL.md frontmatter not closed")

    fm_raw, body = text[4:end_idx], text[end_idx + 5:]
    frontmatter: Dict[str, str] = {}
    lines = fm_raw.splitlines()
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            i += 1
            continue
        indent = len(line) - len(line.lstrip())
        k, v = stripped.split(":", 1)
        key, val = k.strip(), v.strip()
        if val and val[0] in "|>":
            folded = val[0] == ">"
            block: List[str] = []
            i += 1
            while i < n:
                bl = lines[i]
                if not bl.strip():
                    block.append("")
                    i += 1
                    continue
                if (len(bl) - len(bl.lstrip())) <= indent:
                    break
                block.append(bl.strip())
                i += 1
            frontmatter[key] = (" ".join(x for x in block if x) if folded else "\n".join(block)).strip()
            continue
        frontmatter[key] = val.strip("'").strip('"')
        i += 1
    return frontmatter, body


def _extract_section_text(body: str, heading: str) -> str:
    m = re.search(rf"(?im)^##\s+{re.escape(heading)}\s*$\n(?P<content>.*?)(?=\n##\s+|\Z)", body, re.S)
    return m.group("content").strip() if m else ""


def _extract_instruction_lines(body: str) -> List[str]:
    source = _extract_section_text(body, "Instructions") or body
    out: List[str] = []
    for line in source.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if m := re.match(r"^(?:[-*]|\d+\.)\s+(.+)$", stripped):
            out.append(m.group(1).strip())
    if not out:
        for line in source.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                out.append(stripped)
                break
    return out


def _parse_tags(frontmatter: Dict[str, str], body: str) -> List[str]:
    if raw := frontmatter.get("tags", ""):
        return [x.strip() for x in raw.split(",") if x.strip()]
    sec = _extract_section_text(body, "Tags")
    return [m.group(1).strip() for line in sec.splitlines() if (m := re.match(r"^[-*]\s+(.+)$", line.strip()))]


def _parse_allowed_tools(fm: Dict[str, str]) -> List[str]:
    raw = fm.get("allowed_tools", "") or fm.get("allowed-tools", "")
    return [t.strip() for t in raw.replace(",", " ").split() if t.strip()] if raw else []


def _parse_mcp_server_ids(fm: Dict[str, str]) -> List[str]:
    raw = fm.get("mcp_servers", "") or fm.get("mcp-server-ids", "")
    return list(dict.fromkeys(x.strip() for x in raw.replace(",", " ").split() if x.strip())) if raw else []


def _parse_base(raw: str, fallback_id: str, error_prefix: str | None) -> Tuple[Dict[str, Any], str]:
    fm, body = split_frontmatter(raw)
    skill_id = _require_id(fm.get("name", fallback_id))
    label = error_prefix if error_prefix is not None else f"skill {skill_id!r}"
    description = (fm.get("description", "") or "").strip()
    if not description:
        raise SkillSpecError(f"{label}: missing frontmatter `description`")
    return {
        "id": skill_id,
        "name": fm.get("display_name", "") or skill_id,
        "description": description,
        "version": (fm.get("version", "") or "1.0.0").strip(),
        "tags": _parse_tags(fm, body),
        "allowed_tools": _parse_allowed_tools(fm),
        "mcp_server_ids": _parse_mcp_server_ids(fm),
    }, body


def _build_spec(raw: str, fallback_id: str, error_prefix: str | None, skill_path: str | None) -> AgentSkillSpec:
    base, body = _parse_base(raw, fallback_id, error_prefix)
    label = error_prefix if error_prefix is not None else f"skill {base['id']!r}"
    instructions = _extract_instruction_lines(body)
    if not instructions:
        raise SkillSpecError(f"{label}: skill instructions cannot be empty")
    return AgentSkillSpec(
        **base,
        instructions=instructions,
        inputs=_extract_section_text(body, "Inputs"),
        outputs=_extract_section_text(body, "Outputs"),
        skill_path=skill_path if skill_path is not None else f"db:admin/{base['id']}",
    )


def load_skill_metadata_from_str(content: str, skill_id: str) -> AgentSkillMetadata:
    base, _ = _parse_base(content, skill_id, None)
    return AgentSkillMetadata(**base, skill_path=f"db:admin/{base['id']}")


def load_skill_from_str(content: str, skill_id: str) -> AgentSkillSpec:
    return _build_spec(content, skill_id, None, None)


def load_skill_metadata_from_file(path: Path) -> AgentSkillMetadata:
    base, _ = _parse_base(path.read_text(encoding="utf-8"), _require_id(path.parent.name), str(path))
    return AgentSkillMetadata(**base, skill_path=str(path))


def load_skill_from_file(path: Path) -> AgentSkillSpec:
    return _build_spec(path.read_text(encoding="utf-8"), _require_id(path.parent.name), str(path), str(path))


def parse_scripts_json(raw: str) -> List[Dict[str, Any]]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SkillSpecError(f"_scripts.json 解析失败: {exc}") from exc
    if not isinstance(data, list):
        raise SkillSpecError("_scripts.json 必须是 JSON 数组")
    scripts: List[Dict[str, Any]] = []
    for idx, item in enumerate(data):
        if not isinstance(item, dict):
            raise SkillSpecError(f"_scripts.json[{idx}] 必须是对象")
        if "name" not in item:
            raise SkillSpecError(f"_scripts.json[{idx}] 缺少 name 字段")
        scripts.append({
            "name": item["name"],
            "description": item.get("description", ""),
            "language": item.get("language", "python"),
            "timeout": min(int(item.get("timeout", 30)), 120),
            "params_schema": item.get("params_schema"),
            "input_mode": item.get("input_mode", "stdin_json"),
        })
    return scripts


@lru_cache(maxsize=256)
def _cached_runtime_skill(text: str) -> Optional[Tuple[str, str, str]]:
    content = yaml_frontmatter.loads(text)
    name, description = content.get("name"), content.get("description")
    if not name or not description:
        return None
    return str(name), str(description), content.content


def parse_runtime_skill(text: str) -> Optional[Tuple[str, str, str]]:
    """``(name, description, body)`` as the agent framework reads SKILL.md: full YAML, both fields required."""
    cached = len(text) <= 262144
    return _cached_runtime_skill(text) if cached else _cached_runtime_skill.__wrapped__(text)


def prompt_description(content: str) -> Optional[str]:
    """The description the system prompt lists for a skill; None when it declares none a model can read."""
    try:
        parsed = parse_runtime_skill(content)
    except YAMLError as exc:
        logger.warning("SKILL.md frontmatter is not valid YAML; the skill is not listed: %s", exc)
        return None
    return parsed[1] if parsed else None

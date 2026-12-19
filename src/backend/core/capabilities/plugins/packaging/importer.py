"""Plugin manifest detection and normalization for native / Claude Code / Codex packages."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.capabilities.constants import SKILL_MD_NAME
from core.capabilities.plugins.packaging.models import NormalizedMcp, NormalizedPlugin, NormalizedSkill
from core.capabilities.skills.binary_files import pack_directory
from core.harness.registry.package_views import normalize_ui
from core.infra.exceptions import BadRequestError

logger = logging.getLogger(__name__)

EXTENSION_NAMESPACE = "org.hugagent"
_USER_CONFIG_RE = re.compile(r"\$\{user_config\.([A-Za-z0-9_]+)\}")
_ROOT_SKIP_PREFIXES = ("skills/", ".claude-plugin/", ".codex-plugin/", "mcp/")


def manifest_extensions(manifest: Dict[str, Any]) -> Dict[str, Any]:
    ext = manifest.get("extensions")
    ns = ext.get(EXTENSION_NAMESPACE) if isinstance(ext, dict) else None
    return ns if isinstance(ns, dict) else {}


def ext_or_top(manifest: Dict[str, Any], ext: Dict[str, Any], key: str) -> Any:
    return ext.get(key) if key in ext else manifest.get(key)


def detect_manifest(plugin_dir: Path) -> Tuple[str, Path]:
    for kind, rel in (("claude", ".claude-plugin/plugin.json"), ("codex", ".codex-plugin/plugin.json"), ("native", "plugin.json")):
        p = plugin_dir / rel
        if p.is_file():
            return kind, p
    raise BadRequestError(
        message="不是有效的插件包：缺少 plugin.json / .claude-plugin/plugin.json / .codex-plugin/plugin.json"
    )


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise BadRequestError(message=f"清单 JSON 解析失败：{path.name}（{exc}）")
    if not isinstance(data, dict):
        raise BadRequestError(message=f"清单格式错误：{path.name} 必须是对象")
    return data


def _rewrite_path_vars(
    text: str, *, skill_sandbox_dir: Optional[str] = None, plugin_sandbox_dir: str = "/workspace/plugins",
) -> str:
    root = skill_sandbox_dir or plugin_sandbox_dir
    out = text
    for old, new in (
        ("${PLUGIN_ROOT}", root), ("${PLUGIN_DATA}", f"{root}/.data"),
        ("${CLAUDE_PLUGIN_ROOT}", root), ("${CODEX_PLUGIN_ROOT}", root),
        ("${CLAUDE_PLUGIN_DATA}", f"{root}/.data"), ("${CODEX_PLUGIN_DATA}", f"{root}/.data"),
        ("${CLAUDE_PROJECT_DIR}", "/workspace"), ("${CODEX_PROJECT_DIR}", "/workspace"),
    ):
        out = out.replace(old, new)
    return _USER_CONFIG_RE.sub(r"${\1}", out)


def _load_skill_dir(skill_dir: Path) -> Tuple[str, Dict[str, str]]:
    return (skill_dir / SKILL_MD_NAME).read_text(encoding="utf-8"), pack_directory(skill_dir, skip_names={SKILL_MD_NAME})


def _discover_skills(plugin_dir: Path) -> List[NormalizedSkill]:
    out: List[NormalizedSkill] = []
    skills_root = plugin_dir / "skills"
    if skills_root.is_dir():
        for child in sorted(skills_root.iterdir()):
            if child.is_dir() and (child / SKILL_MD_NAME).is_file():
                content, extra = _load_skill_dir(child)
                out.append(NormalizedSkill(name=child.name, skill_content=content, extra_files=extra))
    if (plugin_dir / SKILL_MD_NAME).is_file():
        content, extra = _load_skill_dir(plugin_dir)
        extra = {k: v for k, v in extra.items() if k != "plugin.json" and not k.startswith(_ROOT_SKIP_PREFIXES)}
        out.append(NormalizedSkill(name=plugin_dir.name, skill_content=content, extra_files=extra))
    return out


def _find_mcp_map(plugin_dir: Path, manifest: Dict[str, Any]) -> Dict[str, Any]:
    merged: Dict[str, Any] = {}

    def _merge(obj: Any) -> None:
        if not isinstance(obj, dict):
            return
        inner = obj.get("mcpServers") if isinstance(obj.get("mcpServers"), dict) else obj
        if isinstance(inner, dict):
            for k, v in inner.items():
                if isinstance(v, dict):
                    merged[str(k)] = v

    for fname in ("mcp.json", ".mcp.json"):
        p = plugin_dir / fname
        if p.is_file():
            try:
                _merge(json.loads(p.read_text(encoding="utf-8")))
            except Exception as exc:  # noqa: BLE001
                logger.warning("plugin %s broken: %s", fname, exc)
    p2 = plugin_dir / "mcp" / "servers.json"
    if p2.is_file():
        try:
            arr = json.loads(p2.read_text(encoding="utf-8"))
            if isinstance(arr, list):
                for item in arr:
                    if isinstance(item, dict) and item.get("server_id"):
                        merged[str(item["server_id"])] = item
        except Exception as exc:  # noqa: BLE001
            logger.warning("plugin mcp/servers.json broken: %s", exc)
    if isinstance(manifest.get("mcpServers"), dict):
        _merge(manifest["mcpServers"])
    return merged


def _normalize_mcp_entry(name: str, raw: Dict[str, Any]) -> NormalizedMcp:
    url = raw.get("url")
    if isinstance(url, str) and url.startswith("builtin://"):
        from core.config.mcp_config import mcp_http_url as _mcp_http_url
        from extensions.mcp_servers._ports import PORTS

        server_id = url.removeprefix("builtin://")
        if server_id not in PORTS:
            raise ValueError("unknown bundled MCP service")
        url = _mcp_http_url(server_id)
    command = raw.get("command")
    raw_type = str(raw.get("type") or raw.get("transport") or "").lower().replace("-", "_")

    if url and raw_type != "stdio":
        transport, needs_runtime, note = ("sse" if raw_type == "sse" else "streamable_http"), False, ""
    else:
        transport, needs_runtime, note = "stdio", True, "stdio MCP：需运行时（node/python 等）+ 文件物化，默认装上即禁用"

    plugin_dir_ph = f"/workspace/plugins/{name}"
    rw = lambda s: _rewrite_path_vars(str(s), plugin_sandbox_dir=plugin_dir_ph)
    return NormalizedMcp(
        name=name,
        display_name=str(raw.get("display_name") or name),
        description=str(raw.get("description") or ""),
        transport=transport,
        command=rw(command) if command else command,
        args=[rw(a) for a in (raw.get("args") or [])],
        url=rw(url) if url else url,
        env_vars={k: rw(v) for k, v in (raw.get("env") or raw.get("env_vars") or {}).items()},
        headers={k: rw(v) for k, v in (raw.get("headers") or {}).items()},
        cwd=rw(raw["cwd"]) if raw.get("cwd") else None,
        needs_runtime=needs_runtime,
        note=note,
        tools=[dict(t) for t in (raw.get("tools") or []) if isinstance(t, dict) and t.get("name")],
    )


def _normalize_required_secrets(
    manifest: Dict[str, Any], ext: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    rs = ext_or_top(manifest, ext or {}, "required_secrets")
    if isinstance(rs, list):
        for item in rs:
            if isinstance(item, str):
                out.append({"key": item, "label": item, "required": True})
            elif isinstance(item, dict) and item.get("key"):
                out.append({
                    "key": str(item["key"]),
                    "label": str(item.get("label") or item["key"]),
                    "required": bool(item.get("required", True)),
                })
    uc = manifest.get("userConfig")
    if isinstance(uc, dict):
        for key, spec in uc.items():
            if isinstance(spec, dict):
                out.append({"key": str(key), "label": str(spec.get("title") or key), "required": bool(spec.get("required", False))})
    seen, deduped = set(), []
    for f in out:
        if f["key"] not in seen:
            seen.add(f["key"])
            deduped.append(f)
    return deduped


def _collect_dropped(plugin_dir: Path, manifest: Dict[str, Any], kind: str) -> List[Dict[str, str]]:
    dropped: List[Dict[str, str]] = []
    drop = lambda t, name, reason: dropped.append({"type": t, "name": name, "reason": reason})

    if (plugin_dir / "hooks" / "hooks.json").is_file() or manifest.get("hooks"):
        drop("hooks", "hooks", "本平台无 hook 事件运行时，无法执行")
    for d, label in (("commands", "slash 命令"), ("prompts", "prompts 命令")):
        if (cdir := plugin_dir / d).is_dir():
            for f in sorted(cdir.glob("*.md")):
                drop("command", f.stem, f"{label}：本平台无 slash 命令子系统（可后续转命令式技能）")
    if (adir := plugin_dir / "agents").is_dir():
        for f in sorted(adir.glob("*.md")):
            drop("subagent", f.stem, "本平台 subagent 子系统未集成，暂不激活")
    for key, reason in (
        ("outputStyles", "Claude Code 输出样式，无对应"),
        ("lspServers", "LSP 集成，无对应"),
        ("monitors", "后台监视器，无对应"),
        ("channels", "消息通道，无对应"),
    ):
        if manifest.get(key) or (plugin_dir / ("output-styles" if key == "outputStyles" else key)).exists():
            drop("component", key, reason)
    if (plugin_dir / "themes").is_dir() or (manifest.get("experimental") or {}).get("themes"):
        drop("component", "themes", "Claude Code 主题，无对应")
    if (plugin_dir / ".app.json").is_file() or manifest.get("apps"):
        drop("component", "apps", "Codex/OpenAI App 连接器，生态耦合不可移植")
    return dropped


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", (value or "").lower()).strip("-") or "plugin"


def normalize_admin_config(
    manifest: Dict[str, Any], ext: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    ac = ext_or_top(manifest, ext or {}, "admin_config")
    if not isinstance(ac, dict) or not isinstance(ac.get("fields"), list) or not ac["fields"]:
        return None
    fields = [
        {
            "key": str(f["key"]),
            "label": str(f.get("label") or f["key"]),
            "secret": bool(f.get("secret", False)),
            "description": str(f.get("description") or ""),
        }
        for f in ac["fields"]
        if isinstance(f, dict) and f.get("key")
    ]
    if not fields:
        return None
    mode = str(ac.get("mode") or "all").lower()
    return {
        "mode": mode if mode in ("any", "all") else "all",
        "group": str(ac.get("group") or ""),
        "hint": str(ac.get("hint") or ""),
        "fields": fields,
    }


def normalize_plugin_dir(plugin_dir: Path) -> NormalizedPlugin:
    kind, manifest_path = detect_manifest(plugin_dir)
    manifest = _read_json(manifest_path)
    ext = manifest_extensions(manifest)
    slug = _slugify(str(manifest.get("name") or plugin_dir.name))
    icon = manifest.get("icon")
    if not icon and isinstance(manifest.get("interface"), dict):
        icon = manifest["interface"].get("composerIcon") or manifest["interface"].get("logo")

    skills = _discover_skills(plugin_dir)
    mcp_map = _find_mcp_map(plugin_dir, manifest)
    ext_mcp_meta = ext.get("mcp") if isinstance(ext.get("mcp"), dict) else {}
    for srv_name, meta in ext_mcp_meta.items():
        if isinstance(meta, dict) and srv_name in mcp_map:
            merged = dict(mcp_map[srv_name])
            for k in ("display_name", "description", "tools"):
                if k in meta and k not in merged:
                    merged[k] = meta[k]
            mcp_map[srv_name] = merged
    mcp = [_normalize_mcp_entry(n, raw) for n, raw in sorted(mcp_map.items())]

    dropped = _collect_dropped(plugin_dir, manifest, kind)
    ui, ui_dropped = normalize_ui(ext_or_top(manifest, ext, "ui"))
    dropped.extend(ui_dropped)

    de = ext_or_top(manifest, ext, "default_enabled")
    if isinstance(de, dict):
        default_enabled = {"skills": [str(x) for x in (de.get("skills") or [])], "mcp": [str(x) for x in (de.get("mcp") or [])]}
    else:
        default_enabled = {"skills": [s.name for s in skills], "mcp": [m.name for m in mcp if not m.needs_runtime]}

    if not skills and not mcp and not (ui and ui.get("version") == 3 and ui.get("contributes", {}).get("applications")):
        raise BadRequestError(message="插件包内未发现可导入的技能或 MCP（仅含不可移植组件？）")

    connection = ext_or_top(manifest, ext, "connection")
    return NormalizedPlugin(
        slug=slug,
        name=str(manifest.get("display_name") or manifest.get("name") or slug),
        version=str(manifest.get("version") or "1.0.0"),
        description=str(manifest.get("description") or ""),
        category=str(manifest.get("category") or ""),
        icon=icon,
        kind=kind,
        required_secrets=_normalize_required_secrets(manifest, ext),
        default_enabled=default_enabled,
        skills=skills,
        mcp=mcp,
        dropped=dropped,
        admin_config=normalize_admin_config(manifest, ext),
        connection=str(connection).strip() if connection else None,
        ui=ui,
        package_dir=str(plugin_dir),
    )

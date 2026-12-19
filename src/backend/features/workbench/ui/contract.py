"""Plugin UI contribution contract: validate / normalize ``extensions["org.hugagent"].ui``."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from features.workbench.protocol import UI_VERSION, validate_contributions

from .declarations import _canvas_views, _data_sources, _modules, _shortcuts, _tool_meta, _tool_views
from .primitives import _Dropper

_KIND_PARSERS = {
    "tool_meta": _tool_meta,
    "tool_views": _tool_views,
    "canvas_views": _canvas_views,
    "shortcuts": _shortcuts,
    "data_sources": _data_sources,
    "modules": _modules,
}

def normalize_ui(manifest_ui: Any) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, str]]]:
    """Validate a manifest's ``ui`` block."""
    if not isinstance(manifest_ui, dict):
        return None, []
    dropper = _Dropper()
    version = manifest_ui.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        dropper.drop("ui", "version", "ui.version 必须是 >= 1 的整数")
        return None, dropper.dropped
    if version > UI_VERSION:
        dropper.drop("ui", f"version={version}", f"契约版本高于当前平台支持的 {UI_VERSION}，已整块忽略（请升级 HugAgentOS）",)
        return None, dropper.dropped
    raw_contributes = manifest_ui.get("contributes")
    if not isinstance(raw_contributes, dict):
        dropper.drop("ui", "contributes", "缺少 contributes 对象")
        return None, dropper.dropped
    workbench = None
    if version == UI_VERSION:
        workbench = validate_contributions(raw_contributes, {"source": "plugin"})
        for issue in workbench["errors"]:
            dropper.drop("applications", issue["path"], issue["message"])
    contributes: Dict[str, Any] = {}
    for kind, parser in _KIND_PARSERS.items():
        drop_start = len(dropper.dropped)
        if workbench is not None and kind == "modules":
            parsed = []
            for index, module in enumerate(workbench["modules"]):
                try:
                    parsed.extend(_modules([module], dropper, allow_workspace=True))
                except (AttributeError, TypeError, ValueError):
                    dropper.drop("modules", f"/modules/{index}", "Invalid module fields")
        elif workbench is not None:
            parsed = []
            entries = raw_contributes.get(kind)
            if isinstance(entries, list):
                for entry in entries[:200]:
                    try:
                        parsed.extend(parser([entry], dropper))
                    except (AttributeError, TypeError, ValueError):
                        dropper.drop(kind, "/contributes/" + kind, "Invalid UI contribution")
        else:
            parsed = parser(raw_contributes.get(kind), dropper)
        if version == UI_VERSION:
            for report in dropper.dropped[drop_start:]:
                report.update(name="/contributes/" + kind, reason="Invalid UI contribution")
        if parsed:
            contributes[kind] = parsed
    if workbench is not None:
        # Check against surviving declarations after legacy normalization.
        final = validate_contributions(
            {**contributes, "applications": workbench["applications"]}, {"source": "plugin"}
        )
        for issue in final["errors"]:
            dropper.drop("applications", issue["path"], issue["message"])
        if final["modules"]:
            contributes["modules"] = final["modules"]
        else:
            contributes.pop("modules", None)
        if final["applications"]:
            contributes["applications"] = final["applications"]
    unknown = [
        k
        for k in raw_contributes
        if k not in _KIND_PARSERS and not (k == "applications" and workbench is not None)
    ]
    for key in unknown[:16]:
        dropper.drop("ui", "/contributes" if version == UI_VERSION else str(key)[:64], "未知的贡献点类型，已忽略",)
    if not contributes:
        return None, dropper.dropped
    return {"version": version, "contributes": contributes}, dropper.dropped

def public_contributions(stored: Any, *, slug: str) -> Dict[str, Any]:
    """Browser-facing projection of one plugin's contributions."""
    if not isinstance(stored, dict):
        return {}
    contributes = stored.get("contributes")
    if not isinstance(contributes, dict):
        return {}
    out: Dict[str, Any] = {}
    for kind, entries in contributes.items():
        if (kind not in _KIND_PARSERS and kind != "applications") or not isinstance(entries, list):
            continue
        if kind == "data_sources":
            out[kind] = [
                {
                    "id": e.get("id"),
                    # provider-backed sources have no declared method; the
                    # proxy endpoint is POST-only from the browser's side.
                    "method": e.get("method") or "POST",
                    "params_schema": e.get("params_schema") or {},
                }
                for e in entries
                if isinstance(e, dict) and e.get("id")
            ]
        elif kind == "modules" and stored.get("version") == UI_VERSION:
            out[kind] = [{k: v for k, v in e.items() if k != "resource"} for e in entries]
        else:
            out[kind] = entries
    return {"slug": slug, "version": stored.get("version", UI_VERSION), "contributes": out}

def _find_contribution(stored: Any, kind: str, item_id: str) -> Optional[Dict[str, Any]]:
    if not isinstance(stored, dict):
        return None
    return next((e for e in (stored.get("contributes") or {}).get(kind) or [] if isinstance(e, dict) and e.get("id") == item_id), None)

def find_data_source(stored: Any, source_id: str) -> Optional[Dict[str, Any]]:
    """The full (server-side) definition of one data source, or None."""
    return _find_contribution(stored, "data_sources", source_id)

def find_module(stored: Any, module_id: str) -> Optional[Dict[str, Any]]:
    """The definition of one L2 module, or None."""
    return _find_contribution(stored, "modules", module_id)

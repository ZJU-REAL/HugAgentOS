"""Local-mode folder grants + danger-command policy store."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Tuple

from core.workspace.sandbox.constants import DANGER_CATEGORIES

_LOCK = threading.Lock()
_VALID_MODES = ("read", "readwrite")
_VALID_DISPOSITIONS = ("block", "confirm", "allow")

def _data_dir() -> Path:
    from core.foundation.config.data_dir import local_data_dir
    return local_data_dir()

def _store_path() -> Path:
    return _data_dir() / "local_grants.json"

def _default_state() -> Dict[str, Any]:
    return {"grants": [], "policy": {}}

def _canonical_grant_path(path: str) -> str:
    raw = (path or "").strip()
    return os.path.realpath(os.path.abspath(os.path.expanduser(raw))) if raw else ""

def _load() -> Dict[str, Any]:
    path = _store_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _default_state()
        data.setdefault("grants", [])
        data.setdefault("policy", {})
        return data
    except (OSError, ValueError):
        return _default_state()

def _save(data: Dict[str, Any]) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)

def list_grants() -> List[Dict[str, Any]]:
    return list(_load().get("grants", []))

def add_grant(path: str, mode: str = "readwrite") -> Dict[str, Any]:
    real = _canonical_grant_path(path)
    if not real:
        raise ValueError("授权路径不能为空")
    if mode not in _VALID_MODES:
        raise ValueError(f"mode 必须是 {_VALID_MODES}")
    with _LOCK:
        data = _load()
        grants = [g for g in data.get("grants", []) if _canonical_grant_path(str(g.get("path") or "")) != real]
        entry = {"path": real, "mode": mode}
        grants.append(entry)
        data["grants"] = grants
        _save(data)
    return entry

def ensure_workspace_grant(path: str) -> bool:
    """Grant a folder the user chose to work in read-write, like Codex's workspace-write."""
    real = _canonical_grant_path(path)
    home = _canonical_grant_path(os.path.expanduser("~"))
    if not real or real == home or os.path.dirname(real) == real:
        return False
    for grant in list_grants():
        root = _canonical_grant_path(str(grant.get("path") or ""))
        if grant.get("mode", "readwrite") == "readwrite" and root and (
            real == root or real.startswith(root.rstrip(os.sep) + os.sep)
        ):
            return False
    add_grant(real, "readwrite")
    return True

def remove_grant(path: str) -> None:
    real = _canonical_grant_path(path)
    with _LOCK:
        data = _load()
        data["grants"] = [
            g
            for g in data.get("grants", [])
            if _canonical_grant_path(str(g.get("path") or "")) != real
        ]
        _save(data)

def get_policy() -> Dict[str, str]:
    return dict(_load().get("policy", {}))

def set_policy(policy: Dict[str, str]) -> Dict[str, str]:
    clean: Dict[str, str] = {}
    for key, value in (policy or {}).items():
        if key == "out_of_scope" or key in DANGER_CATEGORIES:
            if value not in _VALID_DISPOSITIONS:
                raise ValueError(f"{key} 的取值必须是 {_VALID_DISPOSITIONS}")
            clean[key] = value
    with _LOCK:
        data = _load()
        data["policy"] = clean
        _save(data)
    return clean


def grants_for_gate(state: Dict[str, Any] | None = None) -> List[Any]:
    """``state`` is an already loaded store (see :func:`security_for_gate`)."""
    from core.workspace.sandbox.permissions.models import Grant

    stored = (state if state is not None else _load()).get("grants", [])
    return [
        Grant(path=g["path"], mode=g.get("mode", "readwrite"))
        for g in stored
        if g.get("path")
    ]


def security_for_gate(approval_mode: str) -> Tuple[List[Any], Any]:
    """Grants and effective policy for one gate decision, from one read of the store."""
    state = _load()
    return grants_for_gate(state), policy_for_gate(approval_mode, state)


def policy_for_gate(approval_mode: str, state: Dict[str, Any] | None = None) -> Any:
    """把输入框里选的权限档（ask / auto / full）翻译成本机策略。

    ``full`` 全部放行（仅记审计）。``ask`` 与 ``auto`` 在这里一致：都走用户配置的分类处置 /
    内置默认，区别是"要不要停下来问"，那由权限网关按危险类别决定。
    """
    from core.workspace.sandbox.permissions.models import Policy
    if approval_mode == "full":
        return Policy(
            out_of_scope="allow",
            workspace_write="allow",
            danger={category: "allow" for category in DANGER_CATEGORIES},
        )
    stored = dict((state if state is not None else _load()).get("policy", {}))
    out_of_scope = stored.get("out_of_scope", "confirm")
    danger = {k: v for k, v in stored.items() if k in DANGER_CATEGORIES}
    return Policy(out_of_scope=out_of_scope, workspace_write="allow", danger=danger)

__all__ = [
    "list_grants",
    "add_grant",
    "remove_grant",
    "get_policy",
    "set_policy",
    "grants_for_gate",
    "policy_for_gate",
    "security_for_gate",
]

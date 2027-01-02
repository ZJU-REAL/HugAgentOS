"""Environment files and typed environment readers behind ``core.foundation.config.settings``."""

from __future__ import annotations

import os
from dataclasses import field
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

_REPO_ROOT = Path(__file__).resolve().parents[5]


def deployment_environment(default: str = "dev") -> str:
    """Deployment environment name: ``ENVIRONMENT`` first, ``ENV`` as its alias.

    It prefixes object-storage keys (uploads, avatars, KB files, spaces,
    skills) and picks the ``.env.<name>`` file, so every caller must resolve
    it the same way. Read at call time so tests can monkeypatch the variables.
    """
    return os.getenv("ENVIRONMENT") or os.getenv("ENV") or default


def _load_env_files() -> None:
    """Load repo-level env files; process env vars win over ``.env.<name>``, which wins over ``.env``."""
    if os.getenv("PYTHON_DOTENV_DISABLED", "").strip().lower() in {"1", "true", "t", "yes", "y"}:
        return
    base_env_path = _REPO_ROOT / ".env"
    base_values = dotenv_values(base_env_path) if base_env_path.exists() else {}

    resolved_env = (
        (
            deployment_environment("")
            or str(base_values.get("ENVIRONMENT") or "")
            or str(base_values.get("ENV") or "")
        )
        .strip()
        .lower()
    )

    candidate_paths = [base_env_path]
    if resolved_env:
        candidate_paths.append(_REPO_ROOT / f".env.{resolved_env}")
    elif (_REPO_ROOT / ".env.dev").exists():
        candidate_paths.append(_REPO_ROOT / ".env.dev")

    merged_values: dict[str, str] = {}
    for path in candidate_paths:
        if not path.exists():
            continue
        for key, value in dotenv_values(path).items():
            if value is not None:
                merged_values[key] = value

    for key, value in merged_values.items():
        os.environ.setdefault(key, value)


_load_env_files()


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default)


def _bool(val: str) -> bool:
    return val.strip().lower() in ("1", "true", "yes")


def _int(val: str, default: int = 0) -> int:
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def _float(val: str, default: float = 0.0) -> float:
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


# Dataclass fields that read one variable each time a settings object is created.
def str_setting(name: str, default: str = "", *, strip: bool = False) -> Any:
    return field(default_factory=lambda: _env(name, default).strip() if strip else _env(name, default))


def bool_setting(name: str, default: bool) -> Any:
    return field(default_factory=lambda: _bool(_env(name, str(default))))


def int_setting(name: str, default: int, *, minimum: int | None = None) -> Any:
    def read() -> int:
        value = _int(_env(name, str(default)), default)
        return value if minimum is None else max(minimum, value)

    return field(default_factory=read)


def float_setting(name: str, default: float) -> Any:
    return field(default_factory=lambda: _float(_env(name, str(default)), default))

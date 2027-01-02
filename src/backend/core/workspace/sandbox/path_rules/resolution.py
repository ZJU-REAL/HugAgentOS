"""Select desktop or container path rules for the registered file tools."""

from typing import Optional

from core.foundation.config import local_mode
from core.foundation.harness.registry import evaluation
from core.workspace.files import edition
from core.workspace.sandbox.path_rules import container, desktop, paths


def current_rules():
    restricted_paths = evaluation.current_path_rules()
    if restricted_paths is not None:
        return restricted_paths
    return desktop if local_mode.local_mode_enabled() else container


def workspace_directory(session_id: str | None, *, scope=None) -> str:
    rules = current_rules()
    if rules is desktop:
        return desktop.workspace_directory(paths.WORKSPACE, session_id, scope=scope)
    return rules.workspace_directory(paths.WORKSPACE, session_id)


def validate_workspace_path(path: str) -> Optional[str]:
    return current_rules().validate_path(path, paths.WORKSPACE)


def to_physical_path(
    path: str, user_id: Optional[str], *, session_id: Optional[str] = None, scope=None
) -> str:
    rules = current_rules()
    if rules is desktop:
        return desktop.resolve_path(path, paths.WORKSPACE, session_id, user_id, scope=scope)
    resolved = edition.resolve_project_path(path, user_id, paths.WORKSPACE, scope)
    if resolved is not None:
        return resolved
    return rules.resolve_path(path, paths.WORKSPACE, session_id, user_id)


def validate_project_scope_path(path: str, project_folder_name: Optional[str]) -> Optional[str]:
    return current_rules().validate_project_scope_path(path, project_folder_name)


def is_myspace_physical(physical_path: str, user_id: Optional[str]) -> bool:
    return current_rules().is_myspace_physical(physical_path, user_id, paths.WORKSPACE)


def parent_dir(path: str) -> str:
    """Return the parent directory portion of ``path`` (no trailing slash)."""
    if "/" not in path:
        return paths.WORKSPACE
    return path.rsplit("/", 1)[0] or paths.WORKSPACE


def basename(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def quote_shell_path(path: str) -> str:
    return current_rules().quote_shell_path(path)


def space_metadata(physical_path: str, user_id: Optional[str]) -> dict:
    """Describe durable mounted space independently of its personal/shared owner."""
    if is_myspace_physical(physical_path, user_id):
        kind = "personal"
    else:
        kind = "team" if edition.is_organization_path(None, user_id, physical_path) else "temporary"
    return {"persistent": kind != "temporary", "space_type": kind}

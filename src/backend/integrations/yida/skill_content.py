"""Resolve the Yida workspace example for the authenticated local account."""
import shlex
from core.foundation.config.local_mode import local_mode_enabled
from core.workspace.sandbox.path_rules.paths import safe_user_id
from integrations.yida.execution import workspace_dir
from integrations.yida.constants import YIDA_WORKSPACE_MOUNT


def adapt(content: str, user_id: str | None) -> str:
    if (local_mode_enabled() and user_id and safe_user_id(user_id)
            and YIDA_WORKSPACE_MOUNT in content):
        return content.replace(YIDA_WORKSPACE_MOUNT, shlex.quote(workspace_dir(user_id).as_posix()))
    return content

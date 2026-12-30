"""Credential contribution for yida."""

from integrations.cli_connection.sandbox import make_sandbox_credentials_hooks
from integrations.yida.constants import YIDA_AUTH_MOUNT
from integrations.yida.cube_credentials import CubeCredentials, command_lock
from integrations.yida.mounts import mounts


def _environment():
    return {"OPENYIDA_AUTH_DIR": YIDA_AUTH_MOUNT}

state, prepare, persist, register = make_sandbox_credentials_hooks(
    name="yida",
    credentials_cls=CubeCredentials,
    mounts_fn=mounts,
    command_marker="openyida",
    prepare_order=3,
    environment=_environment,
    with_persist=True,
    command_scope=command_lock,
)

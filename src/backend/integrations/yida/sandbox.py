"""Credential contribution for yida."""

from integrations.cli_connection.sandbox import make_sandbox_credentials_hooks
from integrations.yida.cube_credentials import CubeCredentials
from integrations.yida.mounts import mounts

state, prepare, persist, register = make_sandbox_credentials_hooks(
    name="yida",
    credentials_cls=CubeCredentials,
    mounts_fn=mounts,
    command_marker="openyida",
    prepare_order=3,
    with_persist=True,
)

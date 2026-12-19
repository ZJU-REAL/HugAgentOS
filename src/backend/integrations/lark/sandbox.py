"""Credential contribution for lark."""

from integrations.cli_connection.sandbox import make_sandbox_credentials_hooks
from integrations.lark.cube_credentials import CubeCredentials
from integrations.lark.mounts import mounts

state, prepare, register = make_sandbox_credentials_hooks(
    name="lark",
    credentials_cls=CubeCredentials,
    mounts_fn=mounts,
    command_marker="lark",
    prepare_order=2,
)

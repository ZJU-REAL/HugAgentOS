"""Credential contribution for email."""

from integrations.cli_connection.sandbox import make_sandbox_credentials_hooks
from integrations.email.cube_credentials import CubeCredentials
from integrations.email.mounts import mounts

state, prepare, register = make_sandbox_credentials_hooks(
    name="email",
    credentials_cls=CubeCredentials,
    mounts_fn=mounts,
    command_marker="himalaya",
    prepare_order=1,
)

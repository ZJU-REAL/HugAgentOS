"""Credential contribution for dingtalk."""

from integrations.cli_connection.sandbox import make_sandbox_credentials_hooks
from integrations.dingtalk.cube_credentials import CubeCredentials
from integrations.dingtalk.environment import dws_extra_envs
from integrations.dingtalk.mounts import mounts

state, prepare, register = make_sandbox_credentials_hooks(
    name="dingtalk",
    credentials_cls=CubeCredentials,
    mounts_fn=mounts,
    command_marker="dws",
    prepare_order=0,
    environment=dws_extra_envs,
)

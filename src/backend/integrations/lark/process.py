"""Per-user lark-cli subprocess environment and runner."""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from integrations.cli_connection.storage import build_isolated_home_env
from integrations.cli_process import run_cli
from integrations.lark import storage as lark_storage
from integrations.lark.constants import LARK_BIN

_STRIP_ENV_KEYS = ("OPENCLAW_HOME", "HERMES_HOME", "LARK_APP_ID", "LARK_APP_SECRET")


def lark_env(user_id: str) -> Dict[str, str]:
    """Environment for running lark-cli subprocesses on the backend: per-user isolated ``HOME``."""
    return build_isolated_home_env(
        lark_storage.lark_home_dir(user_id),
        strip_keys=_STRIP_ENV_KEYS,
        log_tag="lark",
    )


async def run_lark(
    user_id: str,
    args: List[str],
    timeout: int = 40,
    stdin_data: Optional[str] = None,
) -> Tuple[str, str, int]:
    """Run one lark-cli subcommand on the backend as this user; returns (stdout, stderr, exit_code)."""
    return await run_cli(
        LARK_BIN,
        args,
        env=lark_env(user_id),
        timeout=timeout,
        stdin_data=stdin_data,
        label="lark-cli",
    )

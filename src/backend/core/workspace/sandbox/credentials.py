"""Credentials of account-owned cloud commands: environment, mounts, per-command scopes, cleanup."""

import logging
import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from core.foundation.config.store.system_config import SystemConfigService
from core.foundation.harness.registry import sandbox_credentials

logger = logging.getLogger(__name__)


def firecrawl_environment() -> dict[str, str]:
    """Deployment-level credentials for the preinstalled firecrawl CLI, which reads env vars.

    The admin system config (``firecrawl.api_key`` / ``firecrawl.api_url``) is the only
    source; there is no .env fallback. The CLI skips cloud auth when it sees an api_url, and
    a self-hosted instance may need both. With neither set, firecrawl commands fail
    unauthenticated and point the user to the admin console.
    """
    try:
        config = SystemConfigService.get_instance()
        values = {
            "FIRECRAWL_API_KEY": (config.get("firecrawl.api_key") or "").strip(),
            "FIRECRAWL_API_URL": (config.get("firecrawl.api_url") or "").strip(),
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("[firecrawl] read firecrawl config failed: %s", exc)
        return {}
    return {name: value for name, value in values.items() if value}


def credential_environment():
    environment = {}
    for provider in sandbox_credentials():
        if provider.environment:
            environment.update(provider.environment())
    return environment


def credential_mounts(user_id):
    return [
        mount
        for provider in sandbox_credentials()
        if provider.mounts
        for mount in provider.mounts(user_id)
    ]


@asynccontextmanager
async def credential_command_scope(user_id, script):
    async with AsyncExitStack() as stack:
        if user_id:
            for provider in sorted(sandbox_credentials(), key=lambda item: item.prepare_order):
                if provider.command_scope:
                    await stack.enter_async_context(provider.command_scope(user_id, script))
        yield


async def prepare_credentials(host, sandbox, user_id, script):
    if not user_id:
        return
    for provider in sorted(sandbox_credentials(), key=lambda item: item.prepare_order):
        if provider.before_command:
            await provider.before_command(host, sandbox, user_id, script)


async def persist_credentials(host, sandbox, user_id, script):
    if not user_id:
        return
    for provider in sandbox_credentials():
        if provider.after_command:
            await provider.after_command(host, sandbox, user_id, script)


def purge_credential_dir(root: Path) -> None:
    """Delete every file under a per-user credential tree but keep every directory.

    These directories are bind-mounted into the user's running sandboxes, and a bind mount
    follows the **inode**, not the path. Removing one (``shutil.rmtree``) leaves those
    sandboxes with an orphaned directory that stays empty forever, while a later login writes
    to a new inode they never see: "扫码登录成功了，会话里却还报 not configured / 应用未配置".
    """
    if not root.exists():
        return
    for dirpath, _dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            fp = Path(dirpath) / name
            try:
                fp.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.warning("[sandbox] purge credential file failed %s: %s", fp, exc)

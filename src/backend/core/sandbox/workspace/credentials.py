"""Account credential paths and in-place cleanup for persistent mounts."""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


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

"""Bring a conversation a sandbox: restore, attach, renew, and reset for the next one."""

from __future__ import annotations

import asyncio
import shlex
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import core.workspace.sandbox.providers.opensandbox.instances.snapshot_store as snapshot_store
from core.foundation.config.settings import settings
from core.workspace.sandbox.constants import SANDBOX_HOME
from core.workspace.sandbox.errors import SandboxNotFoundError
from core.workspace.sandbox.ownership import prepare_command, sandbox_user
from core.workspace.sandbox.providers.opensandbox.execd import connect, logger, run_as_root
from core.workspace.sandbox.providers.opensandbox.instances.binding import BindingMixin
from core.workspace.sandbox.providers.opensandbox.instances.reclamation import ReclamationMixin
from core.workspace.sandbox.providers.opensandbox.instances.tracking import TrackingMixin
from core.workspace.sandbox.providers.opensandbox.models import SandboxSessionRecord

# Clean all writable paths outside active mountpoints before reusing a container. The
# layout (scratch, HOME skeleton, /myspace) and its ownership are rebuilt right after by
# core/workspace/sandbox/ownership.py's prepare_command; this script creates no dirs, changes no owners.
_RESET_SCRIPT = r"""
import os, re, shutil, signal, stat, sys, time

uid = int(sys.argv[1])
home = sys.argv[2]
keep_top = set(sys.argv[3:])
started = time.time()
mounts = {line.split()[4].encode().decode("unicode_escape") for line in open("/proc/self/mountinfo")}
execd_output = re.compile(r"[0-9a-f]{32}\.(output|stdout|stderr)$")

for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        with open(f"/proc/{pid}/status") as f:
            real_uid = next(int(l.split()[1]) for l in f if l.startswith("Uid:"))
        if real_uid == uid:
            os.kill(int(pid), signal.SIGKILL)
    except (OSError, StopIteration):
        pass

def clear(root, skip=lambda path, info: False):
    for name in os.listdir(root):
        path = os.path.join(root, name)
        info = os.lstat(path)
        if path in mounts or skip(path, info):
            continue
        if stat.S_ISDIR(info.st_mode):
            if any(m.startswith(path + "/") for m in mounts):
                clear(path, skip)
            else:
                shutil.rmtree(path)
        else:
            os.unlink(path)

clear("/workspace", lambda path, info: os.path.dirname(path) == "/workspace"
      and os.path.basename(path) in keep_top)

def system_tmp(path, info):
    if info.st_uid != 0:
        return False
    return not execd_output.search(path) or info.st_mtime > started - 10

for root in ("/tmp", "/var/tmp", "/dev/shm"):
    if os.path.isdir(root):
        clear(root, system_tmp)

clear(home)
for name in os.listdir("/etc/skel"):
    target = os.path.join(home, name)
    if not os.path.lexists(target):
        shutil.copy2(os.path.join("/etc/skel", name), target)
"""


class LifecycleMixin(BindingMixin, TrackingMixin, ReclamationMixin):
    async def _create_session_for(
        self, session_id: str, user_id: Optional[str] = None
    ) -> SandboxSessionRecord:
        """Prefer restoring from this chat's DB snapshot, otherwise acquire/create fresh."""
        snapshot_id = (
            await asyncio.to_thread(snapshot_store.restore_point, session_id)
            if settings.sandbox.opensandbox_snapshot_enabled
            else None
        )
        if snapshot_id:
            sess = await self._create_session_from_snapshot(snapshot_id, user_id=user_id)
            asyncio.create_task(self._defer_snapshot_cleanup(session_id, snapshot_id))
        else:
            sess = await self._create_session(user_id=user_id)
        logger.info(
            "[opensandbox] new session: chat_id=%s sandbox_id=%s restored=%s",
            session_id,
            sess.sandbox.id,
            bool(snapshot_id),
        )
        return sess

    async def _attach_session(
        self, sandbox_id: str, user_id: Optional[str]
    ) -> Optional[SandboxSessionRecord]:
        """Attach to a sandbox bound by another worker; return None only when confirmed missing.

        ``setup_done`` stays False: the layout and ownership step (core/workspace/sandbox/ownership.py)
        is idempotent, so it simply runs once before the first command here.
        """
        try:
            sbx = await connect(sandbox_id, self._make_config(), skip_health_check=True)
        except Exception as exc:  # noqa: BLE001
            logger.info("[opensandbox] attach sandbox_id=%s failed (%s)", sandbox_id, exc)
            if self._is_stale_error(exc):
                return None
            raise
        now = time.monotonic()
        sess = SandboxSessionRecord(
            sandbox=sbx,
            user_id=user_id,
            pool_source="attached",
            last_renew_ts=now,
            last_active_ts=now,
        )
        try:
            await self._renew(sess)
        except SandboxNotFoundError:
            logger.info(
                "[opensandbox] attached sandbox_id=%s is expired; creating a new one", sandbox_id
            )
            return None
        await self._repoint_execd_direct(sbx)
        logger.info("[opensandbox] attached to sandbox_id=%s bound by another worker", sandbox_id)
        return sess

    def _maybe_schedule_renew(self, session_id: str, sess: SandboxSessionRecord) -> None:
        """Rate-limited fire-and-forget server-TTL renew (caller holds session lock)."""
        now = time.monotonic()
        if now - sess.last_renew_ts >= self._renew_min_interval_s:
            sess.last_renew_ts = now
            asyncio.create_task(self._renew_bound_session(session_id, sess))

    async def _renew_in_background(self, session_id: str, sess: SandboxSessionRecord) -> None:
        """Fire-and-forget renew; mark stale only on confirmed SandboxNotFoundError."""
        try:
            await self._renew(sess)
            sess.consecutive_renew_failures = 0
        except Exception as e:  # noqa: BLE001
            stale = isinstance(e, SandboxNotFoundError)
            if not stale:
                sess.consecutive_renew_failures += 1
            logger.warning(
                "[opensandbox] renew session=%s failed (async; stale=%s; consec_fails=%d; %s): %r",
                session_id,
                stale,
                sess.consecutive_renew_failures,
                "marked for recreate on next acquire" if stale else "keeping current sandbox",
                e,
            )
            if stale:
                sess.stale_marked = True

    @staticmethod
    def _is_stale_error(exc: BaseException) -> bool:
        """Return True only when an error proves the container handle is gone."""
        return (
            isinstance(exc, SandboxNotFoundError)
            or getattr(getattr(exc, "error", None), "code", None) == "DOCKER::SANDBOX_NOT_FOUND"
        )

    async def _renew(self, sess: SandboxSessionRecord) -> None:
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=self._session_expiry_s())
        await self._controller.renew(str(sess.sandbox.id), expires_at)

    async def _wipe_workspace(self, sess: SandboxSessionRecord) -> bool:
        """Reset container workspace/tmp/HOME outside mountpoints, then rebuild the layout and ownership."""
        args = [str(sandbox_user()[0]), SANDBOX_HOME, *self.workspace_mount_names]
        cmd = (
            shlex.join(["/opt/python/current/bin/python3", "-c", _RESET_SCRIPT, *args])
            + " && "
            + prepare_command(self._workspace_layout(sess.user_id))
        )
        try:
            result = await run_as_root(sess.sandbox, cmd, 15)
            exit_code = int(getattr(result, "exit_code", 0) or 0)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[opensandbox] 重置沙箱失败 sandbox_id=%s: %r；放弃复用",
                getattr(sess.sandbox, "id", "?"),
                exc,
            )
            return False
        if exit_code != 0:
            logger.warning(
                "[opensandbox] 重置沙箱退出码 %d sandbox_id=%s；放弃复用",
                exit_code,
                getattr(sess.sandbox, "id", "?"),
            )
            return False
        return True

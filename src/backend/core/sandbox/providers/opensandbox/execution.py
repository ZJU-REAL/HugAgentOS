"""OpenSandbox execute/run/file-ops methods (mixin)."""

from __future__ import annotations

import asyncio
import base64
import os
from datetime import timedelta
from shlex import quote as shell_escape
from typing import Any

from core.config.settings import settings
from core.sandbox.constants import SANDBOX_RUN_GID, SANDBOX_RUN_UID
from core.sandbox.protocol import ProcessRequest
from core.sandbox.providers.opensandbox.models import SandboxSessionRecord as _Session
from core.sandbox.providers.opensandbox.runtime import _join_logs, logger, write_file
from core.sandbox.workspace.identity import safe_user_id
from core.sandbox.workspace.paths import WORKSPACE


class _OpenSandboxExecMixin:
    async def reap_idle_sessions(self) -> int:
        """Reconcile sessions, sweep dead warm handles, and reap idle per-user pool sandboxes."""
        reconciled = await self._reconcile_sessions()
        try:
            await self._sandbox_admission().reconcile_if_due()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[opensandbox] capacity reconciliation failed: %s", exc)
        try:
            n_evicted = await self._pool.sweep_and_refill()
            if n_evicted:
                logger.info("[opensandbox] warm-pool swept %d dead idle sandbox(es), refilled", n_evicted)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[opensandbox] warm-pool sweep failed: %s", exc)
        try:
            return reconciled + (await self._jupyter_user_pool.reap_idle(ttl_s=settings.sandbox.idle_ttl_s) or 0)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[opensandbox] jupyter idle pool reap failed: %s", exc)
            return 0

    async def _sync_inputs(self, sess: _Session, req: ProcessRequest) -> None:
        await self._persistent_setup(sess, req)
        if req.user_id and not str(req.user_id).startswith("api_ak_"):
            from core.files.spaces.mounts import skill_mounts_enabled
            from core.sandbox.providers.opensandbox.skills import link_skill_view, stage_skill_view

            if skill_mounts_enabled():
                await link_skill_view(sess.sandbox, req)
            elif os.getenv("DEPLOY_PROFILE") == "kubernetes":
                await stage_skill_view(sess.sandbox, req)
        from core.files.spaces.transport import get_space_transport

        await get_space_transport().before_use(sess.sandbox, req.user_id)
        await self._sync_inputs_to_sandbox(sess.sandbox, req)

    async def _persistent_setup(self, sess: _Session, req: ProcessRequest) -> None:
        """Ensure /workspace/scratch and the per-user /myspace symlink exist before execution."""
        uid = safe_user_id(req.user_id)
        if sess.setup_done and (not uid or sess.myspace_link_uid == uid):
            return
        if getattr(sess.sandbox, "_jx_setup_done", False) and (
            not uid or getattr(sess.sandbox, "_jx_myspace_uid", None) == uid
        ):
            sess.setup_done = True
            sess.myspace_link_uid = getattr(sess.sandbox, "_jx_myspace_uid", None)
            return

        parts = ["mkdir -p /workspace/scratch"]
        if uid:
            mp_q = shell_escape(f"/workspace/myspace/{uid}")
            parts.append(f"{{ [ -d {mp_q} ] || install -d -o {SANDBOX_RUN_UID} -g {SANDBOX_RUN_GID} {mp_q}; }}")
            parts.append(f"if [ -L /myspace ] || [ ! -e /myspace ]; then rm -f /myspace; ln -s {mp_q} /myspace; fi")
        cmd = " && ".join(parts)

        try:
            from opensandbox.models.execd import RunCommandOpts

            result = await asyncio.wait_for(
                sess.sandbox.commands.run(cmd, opts=RunCommandOpts(timeout=timedelta(seconds=8))),
                timeout=12,
            )
            exit_code = int(getattr(result, "exit_code", 0) or 0)
            if exit_code == 0:
                sess.setup_done = True
                if uid:
                    sess.myspace_link_uid = uid
                try:
                    sess.sandbox._jx_setup_done = True  # type: ignore[attr-defined]
                    if uid:
                        sess.sandbox._jx_myspace_uid = uid  # type: ignore[attr-defined]
                except Exception as fallback_error:  # noqa: BLE001
                    from core.infra.failures import record_best_effort_failure
                    record_best_effort_failure("core.sandbox.providers.opensandbox.execution:_persistent_setup", fallback_error)
            else:
                stderr = _join_logs(getattr(getattr(result, "logs", None), "stderr", []) or [])
                logger.warning("[opensandbox] _persistent_setup execd exited %d (will retry next exec): %s", exit_code, stderr[:300])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[opensandbox] _persistent_setup execd failed (will retry next exec): %r", exc)

    async def _sync_inputs_to_sandbox(self, sbx: Any, req: ProcessRequest) -> None:
        """Stage explicit request attachments."""
        tasks = [
            write_file(sbx, f"{WORKSPACE}/{name}", text)
            for src in (req.resource_files, req.input_files)
            for name, text in (src or {}).items()
        ]
        tasks.extend(
            write_file(sbx, f"{WORKSPACE}/{name}", base64.b64decode(b64))
            for name, b64 in (req.input_files_b64 or {}).items()
        )
        if tasks:
            await asyncio.gather(*tasks)

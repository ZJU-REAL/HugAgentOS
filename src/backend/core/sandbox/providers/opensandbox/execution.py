"""OpenSandbox execute/run/file-ops methods (mixin)."""

from __future__ import annotations

import asyncio
import base64
import os
from datetime import timedelta
from typing import Any

from core.config.settings import settings
from core.sandbox.protocol import ProcessRequest
from core.sandbox.providers.opensandbox.models import SandboxSessionRecord as _Session
from core.sandbox.providers.opensandbox.runtime import _join_logs, logger, write_file
from core.sandbox.workspace.identity import safe_user_id
from core.sandbox.workspace.paths import WORKSPACE

# Setup walks /workspace and HOME; 50k files take ~0.2 s, so this only bounds a pathological tree.
_SETUP_TIMEOUT_S = 60


def _log_prepare(sandbox: Any, stdout: str) -> None:
    """Report what setup repaired: anything fixed is a root-owned leftover."""
    from core.sandbox.ownership import prepare_report

    report = prepare_report(stdout)
    level = logger.info if report.get("fixed") or report.get("errors") else logger.debug
    level("[opensandbox] workspace prepared sandbox_id=%s %s", getattr(sandbox, "id", "?"), report)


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
        """Prepare the workspace layout and its ownership (core/sandbox/ownership.py) before execution."""
        uid = safe_user_id(req.user_id)
        if sess.setup_done and (not uid or sess.myspace_link_uid == uid):
            return
        if getattr(sess.sandbox, "_jx_setup_done", False) and (
            not uid or getattr(sess.sandbox, "_jx_myspace_uid", None) == uid
        ):
            sess.setup_done = True
            sess.myspace_link_uid = getattr(sess.sandbox, "_jx_myspace_uid", None)
            return

        # Runs as root through execd. setup_done is marked only on exit 0: a marker set on
        # failure would follow the sandbox through reuse and never be repaired.
        from core.sandbox.ownership import prepare_command

        cmd = prepare_command(self._workspace_layout(req.user_id))

        try:
            from opensandbox.models.execd import RunCommandOpts

            result = await asyncio.wait_for(
                sess.sandbox.commands.run(cmd, opts=RunCommandOpts(timeout=timedelta(seconds=_SETUP_TIMEOUT_S))),
                timeout=_SETUP_TIMEOUT_S + 5,
            )
            exit_code = int(getattr(result, "exit_code", 0) or 0)
            logs = getattr(result, "logs", None)
            if exit_code == 0:
                _log_prepare(sess.sandbox, _join_logs(getattr(logs, "stdout", []) or []))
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
                stderr = _join_logs(getattr(logs, "stderr", []) or [])
                logger.warning("[opensandbox] _persistent_setup execd exited %d (will retry next exec): %s", exit_code, stderr[-300:])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[opensandbox] _persistent_setup execd failed (will retry next exec): %r", exc)

    async def _sync_inputs_to_sandbox(self, sbx: Any, req: ProcessRequest) -> None:
        """Stage explicit request attachments."""
        layout = self._workspace_layout(req.user_id)
        tasks = [
            write_file(sbx, f"{WORKSPACE}/{name}", text, layout)
            for src in (req.resource_files, req.input_files)
            for name, text in (src or {}).items()
        ]
        tasks.extend(
            write_file(sbx, f"{WORKSPACE}/{name}", base64.b64decode(b64), layout)
            for name, b64 in (req.input_files_b64 or {}).items()
        )
        if tasks:
            await asyncio.gather(*tasks)

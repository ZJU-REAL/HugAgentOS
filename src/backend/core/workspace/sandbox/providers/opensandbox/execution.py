"""Prepare a sandbox for a command: layout, skills, space files and attachments."""

from __future__ import annotations

import base64
import os
from typing import Any

from core.foundation.config.settings import settings
from core.workspace.sandbox.ownership import prepare_command, prepare_report
from core.workspace.sandbox.path_rules.paths import WORKSPACE, safe_user_id
from core.workspace.sandbox.protocol import ProcessRequest
from core.workspace.sandbox.providers.opensandbox.execd import (
    joined_output,
    logger,
    run_as_root,
    write_files,
)
from core.workspace.sandbox.providers.opensandbox.models import SandboxSessionRecord
from core.workspace.sandbox.providers.opensandbox.skills import link_skill_view, stage_skill_view
from core.workspace.sandbox.spaces import mounts
from core.workspace.sandbox.spaces import transport as space_transport

# Setup walks /workspace and HOME; 50k files take ~0.2 s, so this only bounds a pathological tree.
_SETUP_TIMEOUT_S = 60


class ExecutionMixin:
    async def reap_idle_sessions(self) -> int:
        """Reconcile sessions and capacity, and reap idle per-user pool sandboxes."""
        reconciled = await self._reconcile_sessions()
        try:
            await self._sandbox_admission().reconcile_if_due()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[opensandbox] capacity reconciliation failed: %s", exc)
        try:
            return reconciled + (
                await self._jupyter_user_pool.reap_idle(ttl_s=settings.sandbox.idle_ttl_s) or 0
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[opensandbox] jupyter idle pool reap failed: %s", exc)
            return 0

    async def _sync_inputs(self, sess: SandboxSessionRecord, req: ProcessRequest) -> None:
        await self._persistent_setup(sess, req)
        if req.user_id and not str(req.user_id).startswith("api_ak_"):
            if mounts.skill_mounts_enabled():
                await link_skill_view(sess.sandbox, req)
            elif os.getenv("DEPLOY_PROFILE") == "kubernetes":
                await stage_skill_view(sess.sandbox, req)
        await space_transport.get_space_transport().before_use(sess.sandbox, req.user_id)
        await self._sync_inputs_to_sandbox(sess.sandbox, req)

    async def _persistent_setup(self, sess: SandboxSessionRecord, req: ProcessRequest) -> None:
        """Prepare the workspace layout and its ownership (core/workspace/sandbox/ownership.py) before execution."""
        uid, sandbox = safe_user_id(req.user_id), sess.sandbox
        if sess.setup_done and (not uid or sess.myspace_link_uid == uid):
            return
        # The sandbox carries the same marker, so a reused one is not prepared again.
        linked = getattr(sandbox, "_jx_myspace_uid", None)
        if getattr(sandbox, "_jx_setup_done", False) and (not uid or linked == uid):
            sess.setup_done, sess.myspace_link_uid = True, linked
            return

        # Runs as root through execd. setup_done is marked only on exit 0: a marker set on
        # failure would follow the sandbox through reuse and never be repaired.
        cmd = prepare_command(self._workspace_layout(req.user_id))
        try:
            result = await run_as_root(sandbox, cmd, _SETUP_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[opensandbox] _persistent_setup execd failed (will retry next exec): %r", exc
            )
            return
        exit_code = int(getattr(result, "exit_code", 0) or 0)
        if exit_code != 0:
            logger.warning(
                "[opensandbox] _persistent_setup execd exited %d (will retry next exec): %s",
                exit_code,
                joined_output(result, "stderr")[-300:],
            )
            return
        # Anything setup had to fix is a root-owned leftover, worth a visible line.
        report = prepare_report(joined_output(result, "stdout"))
        log = logger.info if report.get("fixed") or report.get("errors") else logger.debug
        log(
            "[opensandbox] workspace prepared sandbox_id=%s %s", getattr(sandbox, "id", "?"), report
        )
        sess.setup_done = sandbox._jx_setup_done = True
        if uid:
            sess.myspace_link_uid = sandbox._jx_myspace_uid = uid

    async def _sync_inputs_to_sandbox(self, sbx: Any, req: ProcessRequest) -> None:
        """Stage explicit request attachments."""
        texts = {**(req.resource_files or {}), **(req.input_files or {})}
        files = {f"{WORKSPACE}/{name}": text for name, text in texts.items()}
        for name, encoded in (req.input_files_b64 or {}).items():
            files[f"{WORKSPACE}/{name}"] = base64.b64decode(encoded)
        await write_files(sbx, files, self._workspace_layout(req.user_id))

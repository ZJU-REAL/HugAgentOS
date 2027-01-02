"""The child processes this backend owns: spawned once, restarted when they die, reaped on shutdown."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from core.foundation.infra.failures import record_best_effort_failure
from core.foundation.infra.host_os.proc import no_window_kwargs
from core.foundation.infra.local_runtime import processes
from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)

# ``python -m`` children search their working directory instead of ``src/backend``
# (which running the CLI script would add to ``sys.path``), so the source root is explicit.
_BACKEND_DIR = str(Path(__file__).resolve().parents[4])


def child_env() -> dict:
    """Env for children: inherit ours and force local-only MCP networking."""
    env = dict(os.environ)
    # Both the advertised host and the actual listener stay on loopback for the
    # single-machine profile.
    env["MCP_HOST"] = "127.0.0.1"
    env["MCP_BIND_HOST"] = "127.0.0.1"
    inherited = [entry for entry in env.get("PYTHONPATH", "").split(os.pathsep) if entry]
    env["PYTHONPATH"] = os.pathsep.join(
        [_BACKEND_DIR, *(e for e in inherited if e != _BACKEND_DIR)]
    )
    return env


class SidecarSupervisor:
    """Process handles, the watchdog and their lock; all used on the backend's lifecycle loop."""

    def __init__(self) -> None:
        self.procs: List[Tuple[str, "asyncio.subprocess.Process"]] = []
        # label → argv：看门狗按此重拉挂掉的 sidecar。
        self.specs: dict[str, List[str]] = {}
        self.watchdog: "asyncio.Task | None" = None
        self.shutting_down = False
        self._lock = asyncio.Lock()

    def running(self, label: str) -> Optional["asyncio.subprocess.Process"]:
        return next((p for name, p in self.procs if name == label and p.returncode is None), None)

    async def spawn(
        self, label: str, argv: List[str], *, require_registered: bool = False
    ) -> Optional["asyncio.subprocess.Process"]:
        """The live child for ``label``, started if there is none; None when it cannot start."""
        async with self._lock:
            if self.shutting_down or (require_registered and self.specs.get(label) != argv):
                return None
            return self.running(label) or await self.create(label, argv)

    async def create(self, label: str, argv: List[str]) -> Optional["asyncio.subprocess.Process"]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                env=child_env(),
                # A GUI-launched Windows parent may have no console handles to
                # inherit. Pass its log streams explicitly so uvicorn can configure
                # logging; use a valid null handle when no stream is available.
                stdout=(sys.stdout or subprocess.DEVNULL) if os.name == "nt" else None,
                stderr=(sys.stderr or subprocess.DEVNULL) if os.name == "nt" else None,
                **no_window_kwargs(),
            )
            self.procs.append((label, proc))
            self.specs[label] = list(argv)
            logger.info("local_sidecar_spawned", sidecar=label, pid=proc.pid)
            return proc
        except Exception as exc:  # noqa: BLE001 — normalized into readiness failure by caller
            logger.warning("local_sidecar_spawn_failed", sidecar=label, error=str(exc))
            return None

    def start_watchdog(self) -> None:
        """看门狗：sidecar 进程挂掉后自动重拉，带 10s 退避，关停期间不再拉起。"""
        if self.watchdog is None or self.watchdog.done():
            self.watchdog = asyncio.get_event_loop().create_task(self.supervise())

    async def supervise(self) -> None:
        while True:
            await asyncio.sleep(20)
            if self.shutting_down:
                return
            for label, proc in list(self.procs):
                if proc.returncode is None:
                    continue
                logger.warning("local_sidecar_exited", sidecar=label, returncode=proc.returncode)
                with contextlib.suppress(ValueError):
                    self.procs.remove((label, proc))
                argv = self.specs.get(label)
                if not argv or self.shutting_down:
                    continue
                await asyncio.sleep(10)
                if await self.spawn(label, argv, require_registered=True) is None:
                    logger.warning("local_sidecar_respawn_failed", sidecar=label)
                    if not self.shutting_down and self.specs.get(label) == argv:
                        self.procs.append((label, proc))  # Still owned: try again next round.

    async def stop(self) -> None:
        """Terminate managed children (SIGTERM, then SIGKILL) on shutdown."""
        self.shutting_down = True
        if self.watchdog is not None:
            self.watchdog.cancel()
            self.watchdog = None
        async with self._lock:
            if not self.procs:
                return
            for label, proc in self.procs:
                if proc.returncode is not None:
                    continue
                if os.name == "nt":
                    await processes.terminate_process_trees([proc.pid])
                    continue
                try:
                    proc.send_signal(signal.SIGTERM)
                except ProcessLookupError:
                    continue
                except Exception as exc:  # noqa: BLE001
                    logger.warning("local_sidecar_term_failed", sidecar=label, error=str(exc))
            # Give them a moment, then hard-kill stragglers.
            for label, proc in self.procs:
                if proc.returncode is not None:
                    continue
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    try:
                        proc.kill()
                    except Exception as fallback_error:  # noqa: BLE001
                        record_best_effort_failure(
                            "core.foundation.infra.local_runtime.supervisor:stop", fallback_error
                        )
                logger.info("local_sidecar_stopped", sidecar=label)
            self.procs.clear()

    async def discard(self, label: str, proc) -> None:
        """Bounded cleanup and ownership revocation serialized with restarts."""
        async with self._lock:
            try:
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=5)
                    except asyncio.TimeoutError:
                        with contextlib.suppress(ProcessLookupError):
                            proc.kill()
                        await asyncio.wait_for(proc.wait(), timeout=5)
            finally:
                self.procs[:] = [(name, p) for name, p in self.procs if p is not proc]
                self.specs.pop(label, None)


supervisor = SidecarSupervisor()

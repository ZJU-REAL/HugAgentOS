"""OpenSandbox session/snapshot/creation methods (mixin)."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional

import core.sandbox.sessions.registry as session_registry
import core.sandbox.providers.opensandbox.snapshot_store as snapshot_store
from core.config.settings import settings
from core.sandbox.constants import SNAPSHOT_JOB_CREATING
from core.sandbox.errors import SandboxError, SandboxNotFoundError
from core.sandbox.providers.opensandbox.models import SandboxSessionRecord as _Session
from core.sandbox.providers.opensandbox.runtime import logger, raise_sandbox_http_error
from core.sandbox.providers.opensandbox.snapshot_store import (
    _get_db_session_local,
    _get_snapshot_model,
)

_SNAPSHOT_STATE_READY = "Ready"
_SNAPSHOT_TERMINAL_FAILURE_STATES = frozenset({"Failed", "Error"})
_SNAPSHOT_STATE_MISSING = "Missing"


def _run_snapshot_db(fn: Callable):
    with _get_db_session_local()() as db:
        return fn(db, _get_snapshot_model())


class _OpenSandboxSnapshotsMixin:
    _SNAPSHOT_CONCURRENCY = 2
    _SNAPSHOT_IDLE_LOOP_INTERVAL_S = 60
    _SNAPSHOT_RETRY_BASE_S = 300
    _SNAPSHOT_RETRY_MAX_S = 3600
    _SNAPSHOT_SETTLE_DEADLINE_S = 1800
    _SNAPSHOT_CLOCK_SKEW_S = 30
    _SNAPSHOT_GC_LOOP_INTERVAL_S = 3600
    _GC_DELETE_CONCURRENCY = 5
    _DELETION_BATCH_LIMIT = 20

    async def _lookup_snapshot(self, chat_id: str) -> Optional[str]:
        """Return the unexpired snapshot_id for chat_id, or None."""
        def _query(db, Model) -> Optional[str]:
            row = (
                db.query(Model)
                .filter(Model.chat_id == chat_id, Model.expires_at > datetime.now(timezone.utc))
                .one_or_none()
            )
            return row.snapshot_id if row else None

        return await asyncio.to_thread(_run_snapshot_db, _query)

    async def _delete_snapshot_row(self, chat_id: str, snapshot_id: str) -> None:
        """Delete the chat_sandbox_snapshots row without touching the remote snapshot."""
        def _delete(db, Model) -> None:
            db.query(Model).filter(Model.chat_id == chat_id, Model.snapshot_id == snapshot_id).delete()
            db.commit()

        await asyncio.to_thread(_run_snapshot_db, _delete)

    async def _defer_snapshot_cleanup(self, chat_id: str, snapshot_id: str) -> None:
        """Shorten DB retention to 1 hour after restore so GC retries once unreferenced."""
        def _mark_short_retention(db, Model) -> None:
            row = (
                db.query(Model)
                .filter(Model.chat_id == chat_id, Model.snapshot_id == snapshot_id)
                .one_or_none()
            )
            if row is not None:
                row.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
                db.commit()

        try:
            await asyncio.to_thread(_run_snapshot_db, _mark_short_retention)
        except Exception as e:  # noqa: BLE001
            logger.warning("[opensandbox] mark used snapshot=%s for short retention failed: %s", snapshot_id, e)

    async def _periodic_until_shutdown(
        self, name: str, fn: Callable[[], Awaitable[None]], interval_s: int,
    ) -> None:
        """Run fn() every interval_s seconds until _snapshot_workers_shutdown is set."""
        while not self._snapshot_workers_shutdown.is_set():
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("[opensandbox] %s loop iteration failed: %s", name, e)
            try:
                await asyncio.wait_for(self._snapshot_workers_shutdown.wait(), timeout=interval_s)
                break
            except asyncio.TimeoutError:
                pass

    async def _snapshot_idle_sessions_loop(self) -> None:
        logger.info(
            "[opensandbox] snapshot_idle worker started (threshold=%ds, interval=%ds)",
            settings.sandbox.idle_ttl_s, self._SNAPSHOT_IDLE_LOOP_INTERVAL_S,
        )
        await self._periodic_until_shutdown(
            "snapshot_idle", self._snapshot_idle_sessions_once, self._SNAPSHOT_IDLE_LOOP_INTERVAL_S,
        )

    async def _snapshot_idle_sessions_once(self) -> None:
        """One scan: discover/protect idle sessions, settle recorded jobs, start new snapshots, drain deletions."""
        await self._discover_idle_sessions()
        await self._protect_queued_snapshots(list(self._sessions.items()))
        jobs = await asyncio.to_thread(snapshot_store.load_jobs)
        async with asyncio.TaskGroup() as group:
            for job in jobs.values():
                group.create_task(self._settle_snapshot_job(job))
        jobs = await asyncio.to_thread(snapshot_store.load_jobs)
        in_flight = sum(job.state == SNAPSHOT_JOB_CREATING for job in jobs.values())
        await self._start_idle_snapshots(
            list(self._sessions.items()), jobs, self._SNAPSHOT_CONCURRENCY - in_flight,
        )
        await self._drain_snapshot_deletions()

    async def _settle_snapshot_job(self, job: snapshot_store.SnapshotJob) -> None:
        try:
            if job.state == SNAPSHOT_JOB_CREATING:
                if self._snapshot_job_overdue(job):
                    await self._fail_snapshot_job(
                        job, f"not settled within {self._SNAPSHOT_SETTLE_DEADLINE_S}s", remote_left=True,
                    )
                    return
                state = await self._snapshot_state(job.snapshot_id)
                if state == _SNAPSHOT_STATE_READY:
                    await self._commit_snapshot_job(job)
                elif state == _SNAPSHOT_STATE_MISSING:
                    await self._fail_snapshot_job(job, "snapshot disappeared on the controller", remote_left=False)
                elif state in _SNAPSHOT_TERMINAL_FAILURE_STATES:
                    await self._fail_snapshot_job(job, f"controller reported {state}", remote_left=True)
            elif await session_registry.lookup(job.chat_id) != job.sandbox_id:
                await asyncio.to_thread(snapshot_store.forget_job, job.chat_id)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning("[opensandbox] settle snapshot job chat=%s snapshot=%s failed: %s", job.chat_id, job.snapshot_id, e)

    async def _commit_snapshot_job(self, job: snapshot_store.SnapshotJob) -> None:
        """Promote a Ready snapshot to restore point and release the container if still current."""
        chat_id = job.chat_id
        sess = self._sessions.get(chat_id)
        if sess is None or str(sess.sandbox.id) != job.sandbox_id:
            if not await self._snapshot_job_is_current(job):
                await self._discard_snapshot_job(job)
            return
        lock = await self._get_session_lock(chat_id)
        if lock.locked():
            return
        async with lock, session_registry.claim(chat_id):
            if self._sessions.get(chat_id) is not sess:
                return
            if not await self._snapshot_job_is_current(job):
                await self._discard_snapshot_job(job)
                return
            old_snapshot_id = await asyncio.to_thread(
                snapshot_store.promote_job, chat_id, job.snapshot_id, expires_at=self._snapshot_expires_at(),
            )
            await self._destroy_session(chat_id, sess, reuse_sandbox=True)
        logger.info("[opensandbox] parked chat=%s snapshot=%s (replaced_old=%s)", chat_id, job.snapshot_id, old_snapshot_id or "none")

    async def _snapshot_job_is_current(self, job: snapshot_store.SnapshotJob) -> bool:
        started = job.started_at.timestamp() - self._SNAPSHOT_CLOCK_SKEW_S
        return (
            await session_registry.lookup(job.chat_id) == job.sandbox_id
            and not await session_registry.used_since(job.chat_id, started)
        )

    def _snapshot_job_overdue(self, job: snapshot_store.SnapshotJob) -> bool:
        return (datetime.now(timezone.utc) - job.started_at).total_seconds() > self._SNAPSHOT_SETTLE_DEADLINE_S

    def _snapshot_expires_at(self) -> datetime:
        return datetime.now(timezone.utc) + timedelta(days=settings.sandbox.opensandbox_snapshot_retention_days)

    async def _fail_snapshot_job(self, job: snapshot_store.SnapshotJob, reason: str, *, remote_left: bool) -> None:
        await asyncio.to_thread(
            snapshot_store.record_failure,
            job.chat_id, sandbox_id=job.sandbox_id, attempt_snapshot_id=job.snapshot_id,
            remote_left=remote_left, started_at=job.started_at, error=reason,
            retry_after=self._snapshot_retry_after,
        )
        logger.warning("[opensandbox] snapshot chat=%s sandbox=%s snapshot=%s failed: %s", job.chat_id, job.sandbox_id, job.snapshot_id, reason)

    def _snapshot_retry_after(self, failures: int) -> datetime:
        delay = min(self._SNAPSHOT_RETRY_BASE_S * 2 ** max(0, failures - 1), self._SNAPSHOT_RETRY_MAX_S)
        return datetime.now(timezone.utc) + timedelta(seconds=delay)

    async def _discard_snapshot_job(self, job: snapshot_store.SnapshotJob) -> None:
        await asyncio.to_thread(
            snapshot_store.discard_job, job.chat_id, job.snapshot_id,
            "chat changed or moved since the snapshot started",
        )
        logger.info("[opensandbox] discarded snapshot=%s chat=%s: chat changed since it started", job.snapshot_id, job.chat_id)

    async def _drain_snapshot_deletions(self) -> None:
        """Delete queued snapshots least-tried first; refused deletes remain queued."""
        pending = await asyncio.to_thread(snapshot_store.load_deletions, self._DELETION_BATCH_LIMIT)
        sem = asyncio.Semaphore(self._GC_DELETE_CONCURRENCY)

        async def delete(snapshot_id: str) -> None:
            async with sem:
                try:
                    await self._delete_snapshot(snapshot_id)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    attempts = await asyncio.to_thread(snapshot_store.deletion_failed, snapshot_id, str(e))
                    log = logger.error if attempts and attempts % 60 == 0 else logger.warning
                    log("[opensandbox] delete snapshot=%s failed (attempt %d): %s", snapshot_id, attempts, e)
                    return
                await asyncio.to_thread(snapshot_store.deletion_done, snapshot_id)

        await asyncio.gather(*(delete(snapshot_id) for snapshot_id in pending))

    async def _start_idle_snapshots(
        self,
        entries: list[tuple[str, _Session]],
        jobs: dict[str, snapshot_store.SnapshotJob],
        slots: int,
    ) -> None:
        """Start snapshots for idle sessions round-robin while controller slots remain."""
        if slots <= 0 or not entries:
            return
        threshold = settings.sandbox.idle_ttl_s
        now, wall_now = time.monotonic(), datetime.now(timezone.utc)
        candidates: list[tuple[str, _Session]] = []
        offset = getattr(self, "_snapshot_scan_offset", 0) % len(entries)
        entries = entries[offset:] + entries[:offset]
        for index, (chat_id, sess) in enumerate(entries):
            self._snapshot_scan_offset = offset + index + 1
            job = jobs.get(chat_id)
            if (job is not None and not job.may_retry(wall_now)) or now - sess.last_active_ts < threshold:
                continue
            if await session_registry.in_use_elsewhere(chat_id, threshold):
                continue
            candidates.append((chat_id, sess))
            if len(candidates) >= slots:
                break
        async with asyncio.TaskGroup() as group:
            for chat_id, sess in candidates:
                group.create_task(self._start_snapshot(chat_id, sess))

    async def _start_snapshot(self, chat_id: str, sess: _Session) -> None:
        """Request a controller snapshot and record the job without waiting for completion."""
        sandbox_id = str(sess.sandbox.id)
        try:
            lock = await self._get_session_lock(chat_id)
            if lock.locked():
                logger.info("[opensandbox] snapshot chat=%s skipped: session lock held", chat_id)
                return
            async with lock, session_registry.claim(chat_id):
                if self._sessions.get(chat_id) is not sess:
                    return
                if await session_registry.lookup(chat_id) != sandbox_id:
                    await self._release_session(chat_id, sess, detach_only=True)
                    return
                if await session_registry.in_use_elsewhere(chat_id, settings.sandbox.idle_ttl_s):
                    logger.info("[opensandbox] snapshot chat=%s skipped: still in use elsewhere", chat_id)
                    return
                previous = await asyncio.to_thread(snapshot_store.get_job, chat_id)
                if previous is not None and not previous.may_retry(datetime.now(timezone.utc)):
                    return
                failures = previous.failures if previous is not None else 0
                try:
                    await self._renew(sess)
                    await session_registry.renew_binding(chat_id, sandbox_id)
                except Exception as exc:
                    logger.warning("[opensandbox] pre-snapshot renewal failed sandbox=%s: %s", sandbox_id, exc)
                started_at = datetime.now(timezone.utc)
                try:
                    snapshot_id = await asyncio.shield(self._request_snapshot(
                        chat_id, sandbox_id, started_at=started_at, failures=failures,
                    ))
                except SandboxNotFoundError:
                    sess.stale_marked = True
                    await self._destroy_session(chat_id, sess)
                    await asyncio.to_thread(snapshot_store.forget_job, chat_id)
                    logger.warning("[opensandbox] retired missing sandbox=%s session=%s", sandbox_id, chat_id)
                    return
                except SandboxError as exc:
                    await asyncio.to_thread(
                        snapshot_store.record_failure,
                        chat_id, sandbox_id=sandbox_id, attempt_snapshot_id=None, remote_left=False,
                        started_at=started_at, error=str(exc), retry_after=self._snapshot_retry_after,
                    )
                    logger.warning("[opensandbox] snapshot chat=%s rejected: %s", chat_id, exc)
                    return
                logger.info("[opensandbox] snapshot chat=%s sandbox=%s started snapshot=%s", chat_id, sandbox_id, snapshot_id)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning("[opensandbox] snapshot chat=%s sandbox=%s failed to start: %s", chat_id, sandbox_id, e)

    async def _request_snapshot(self, chat_id: str, sandbox_id: str, *, started_at, failures: int) -> str:
        snapshot_id = await self._take_snapshot(sandbox_id)
        try:
            await asyncio.to_thread(
                snapshot_store.record_creating,
                chat_id, sandbox_id=sandbox_id, snapshot_id=snapshot_id, started_at=started_at, failures=failures,
            )
        except Exception:
            logger.error("[opensandbox] snapshot=%s chat=%s accepted but not recorded; delete it on the controller", snapshot_id, chat_id)
            raise
        return snapshot_id

    async def _snapshot_gc_loop(self) -> None:
        logger.info(
            "[opensandbox] snapshot_gc worker started (retention=%dd, interval=%ds)",
            settings.sandbox.opensandbox_snapshot_retention_days, self._SNAPSHOT_GC_LOOP_INTERVAL_S,
        )
        await self._periodic_until_shutdown(
            "snapshot_gc", self._snapshot_gc_once, self._SNAPSHOT_GC_LOOP_INTERVAL_S,
        )

    async def _snapshot_gc_once(self) -> None:
        def _query_expired(db, Model) -> list[tuple[str, str]]:
            rows = db.query(Model).filter(Model.expires_at < datetime.now(timezone.utc)).all()
            return [(r.chat_id, r.snapshot_id) for r in rows]

        expired = await asyncio.to_thread(_run_snapshot_db, _query_expired)
        if not expired:
            return
        logger.info("[opensandbox] snapshot_gc found %d expired", len(expired))
        sem = asyncio.Semaphore(self._GC_DELETE_CONCURRENCY)

        async def _delete_one(snapshot_id: str) -> bool:
            async with sem:
                try:
                    await self._delete_snapshot(snapshot_id)
                    return True
                except Exception as e:  # noqa: BLE001
                    logger.warning("[opensandbox] gc: delete remote snapshot=%s failed (will retry next round): %s", snapshot_id, e)
                    return False

        results = await asyncio.gather(*(_delete_one(snap_id) for _, snap_id in expired))
        for (chat_id, snapshot_id), ok in zip(expired, results):
            if not ok:
                continue
            try:
                await self._delete_snapshot_row(chat_id, snapshot_id)
            except Exception as e:  # noqa: BLE001
                logger.warning("[opensandbox] gc: delete db row chat=%s failed: %s", chat_id, e)

    async def _take_snapshot(self, sandbox_id: str) -> str:
        """POST /v1/sandboxes/{id}/snapshots and return accepted snapshot_id."""
        url = f"{self._domain.rstrip('/')}/v1/sandboxes/{sandbox_id}/snapshots"
        resp = await self._get_http_client().post(url, headers={"Content-Type": "application/json"}, json={})
        raise_sandbox_http_error(resp, sandbox_id, f"create snapshot failed (sandbox={sandbox_id})")
        data = resp.json()
        snap_id = data.get("id") or data.get("snapshotId")
        if not snap_id:
            raise SandboxError(f"create snapshot returned no id (sandbox={sandbox_id}): {data!r}")
        return str(snap_id)

    async def _snapshot_state(self, snapshot_id: str) -> str:
        """Read GET /v1/snapshots/{id} status.state, or Missing on 404."""
        resp = await self._get_http_client().get(f"{self._domain.rstrip('/')}/v1/snapshots/{snapshot_id}")
        if resp.status_code == 404:
            return _SNAPSHOT_STATE_MISSING
        if resp.status_code >= 400:
            raise SandboxError(f"poll snapshot {snapshot_id} failed: HTTP {resp.status_code}")
        return (resp.json().get("status") or {}).get("state", "")

    async def _delete_snapshot(self, snapshot_id: str) -> None:
        """DELETE /v1/snapshots/{id} (404 treated as idempotent success)."""
        resp = await self._get_http_client().delete(f"{self._domain.rstrip('/')}/v1/snapshots/{snapshot_id}", headers={})
        if resp.status_code == 404:
            return
        if resp.status_code >= 400:
            raise SandboxError(f"delete snapshot {snapshot_id} failed: HTTP {resp.status_code} {resp.text[:300]}")

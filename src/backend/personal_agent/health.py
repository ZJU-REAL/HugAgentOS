"""HealthBoard: one row per background loop, written only by the loop that registered it.

A row is keyed by (name, owner). ``owner`` is the process identity, so two
backend processes each keep their own rows and never write each other's.
The loop calls ``beat`` every cycle, ``ok`` after a successful cycle and
``error(detail)`` after a failed one. The beats of a process's loops are written
together, each with the time its own loop gave it (:class:`_Beats`). Three failures in a row turn the row to
``error``; one success turns it back to ``ok``. A row whose beat is older than
three intervals is reported as stale by :func:`board`, which catches a loop
that stopped without raising.
"""
import logging
import threading
import time
from datetime import timedelta

from sqlalchemy import Column, Float, Integer, String, bindparam, delete, select, update

from core.foundation.db import engine
from core.foundation.db.engine import Base
from core.foundation.db.utc_datetime import UTCDateTime
from core.foundation.infra.time import utc_now

log = logging.getLogger(__name__)
FAILURES_FOR_ERROR = 3
STALE_INTERVALS = 3
# Fast loops (the worker steps its tasks every second) beat at most this often.
MIN_BEAT_SEC = 5.0


class PersonalRuntimeHealth(Base):
    __tablename__ = "personal_runtime_health"
    name = Column(String(100), primary_key=True)
    owner = Column(String(100), primary_key=True)
    status = Column(String(16), nullable=False, default="ok")
    detail = Column(String(500))
    interval_sec = Column(Float, nullable=False, default=0)
    failures = Column(Integer, nullable=False, default=0)
    failing_since = Column(UTCDateTime(timezone=True))
    beat_at = Column(UTCDateTime(timezone=True))
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)


class _Beats:
    """The beats of this process's loops that are not stored yet, written in one transaction.

    About ten loops beat every few seconds. The beat that finds the last write MIN_BEAT_SEC old, or its own
    row an interval old, writes what all of them left here since: one commit instead of one per loop. A loop that
    stopped leaves nothing, so its row grows stale whatever the others write."""

    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}
        self.written = 0.0

    def add(self, entry):
        """Keep the beat of an entry; the beats to store now, or none."""
        now = time.monotonic()
        with self.lock:
            self.pending[entry.name, entry.owner] = (utc_now(), entry)
            if now - self.written < MIN_BEAT_SEC and now - entry.stored < entry.interval: return []
            due, self.pending, self.written = self.pending, {}, now
            for _, waiting in due.values(): waiting.stored = now
        return [{"loop": name, "process": owner, "at": at} for (name, owner), (at, _) in due.items()]

    def drop(self, entry):
        with self.lock: self.pending.pop((entry.name, entry.owner), None)


_beats = _Beats()


class HealthEntry:
    """The single writer of one HealthBoard row. Writes never raise into the loop."""

    def __init__(self, name, owner, interval):
        self.name, self.owner = name, owner
        self.interval = max(float(interval), MIN_BEAT_SEC)
        self.failures = 0
        self.last_beat = 0.0
        # When this row's beat was last stored.
        self.stored = 0.0
        self.status = "ok"

    def register(self):
        """Create this row and drop rows of the same name whose owner stopped beating."""
        def write(db):
            now = utc_now()
            for row in db.scalars(select(PersonalRuntimeHealth).where(
                    PersonalRuntimeHealth.name == self.name, PersonalRuntimeHealth.owner != self.owner)).all():
                if row.beat_at is None or now - row.beat_at > timedelta(seconds=STALE_INTERVALS * row.interval_sec):
                    db.delete(row)
            row = db.get(PersonalRuntimeHealth, (self.name, self.owner)) or PersonalRuntimeHealth(name=self.name, owner=self.owner)
            row.status, row.detail, row.failures, row.failing_since = "ok", None, 0, None
            row.interval_sec, row.beat_at = self.interval, now
            db.merge(row)
        self._write(write)
        self.last_beat = self.stored = time.monotonic()

    @property
    def beat_due(self):
        return time.monotonic() - self.last_beat >= self.interval / 2

    @property
    def recovering(self):
        return self.failures > 0 or self.status != "ok"

    def beat(self):
        if not self.beat_due:
            return
        self.last_beat = time.monotonic()
        beats = _beats.add(self)
        if not beats: return
        # Only rows that exist: a row another process dropped as dead is not written again.
        table = PersonalRuntimeHealth.__table__
        self._write(lambda db: db.connection().execute(update(table).where(
            table.c.name == bindparam("loop"), table.c.owner == bindparam("process"))
            .values(beat_at=bindparam("at"), updated_at=utc_now()), beats))

    def ok(self):
        if not self.recovering:
            return
        self.failures, self.status = 0, "ok"
        self._update(status="ok", detail=None, failures=0, failing_since=None)

    def error(self, detail, fatal=False):
        """Record one failure. ``fatal`` (the loop has exited) marks the row at once."""
        self.failures += 1
        values = {"detail": str(detail)[:500], "failures": self.failures}
        if self.failures == 1:
            values["failing_since"] = utc_now()
        if fatal or self.failures >= FAILURES_FOR_ERROR:
            self.status = values["status"] = "error"
        self._update(**values)

    def unregister(self):
        _beats.drop(self)
        self._write(lambda db: db.execute(delete(PersonalRuntimeHealth).where(
            PersonalRuntimeHealth.name == self.name, PersonalRuntimeHealth.owner == self.owner)))

    def _update(self, **values):
        def write(db):
            row = db.get(PersonalRuntimeHealth, (self.name, self.owner))
            if row is None:
                return
            for key, value in values.items():
                setattr(row, key, value)
        self._write(write)

    def _write(self, fn):
        try:
            with engine.SessionLocal() as db:
                fn(db)
                db.commit()
        except Exception as exc:
            log.debug("Personal health write for %s failed (%s)", self.name, type(exc).__name__)


def board(db):
    """Every row with its effective status: stored ``error`` or a stale beat both read as error."""
    now = utc_now()
    entries = []
    for row in db.scalars(select(PersonalRuntimeHealth).order_by(PersonalRuntimeHealth.name, PersonalRuntimeHealth.owner)).all():
        stale = row.beat_at is None or now - row.beat_at > timedelta(seconds=STALE_INTERVALS * row.interval_sec)
        entries.append({
            "name": row.name, "owner": row.owner,
            "status": "error" if stale or row.status == "error" else row.status,
            "stale": stale, "detail": row.detail or ("no heartbeat" if stale else None),
            "failures": row.failures, "failing_since": row.failing_since and row.failing_since.isoformat(),
            "interval_sec": row.interval_sec, "beat_at": row.beat_at and row.beat_at.isoformat(),
        })
    return entries

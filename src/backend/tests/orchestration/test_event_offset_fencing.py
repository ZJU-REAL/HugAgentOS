"""每个流式事件都要证明自己仍是本轮合法作者，但不必每个字都查库。

本进程发现的租约丢失立刻熔断；别的进程的判定靠限频回库检查；终止事件走带租约的写。
"""

from __future__ import annotations

import asyncio
import time

import pytest
from core.runs.events.writer import EventOffsets
from core.runs.constants import CANCEL_VISIBILITY_SEC, OFFSET_RESERVATION
from core.runs.journal.run_journal import RunLeaseLost


class CountingJournal:
    """记下真实 journal 会为此付出的数据库往返次数。"""

    def __init__(self) -> None:
        self.reserves = 0
        self.lease_reads = 0
        self.terminal_allocations = 0
        self._next = 0

    def allocate_event_offset(self, run_id, owner=None, count=1, terminal=False):
        self.reserves += 1
        if terminal:
            self.terminal_allocations += 1
        base = self._next
        self._next += count
        return base

    def require_lease(self, run_id, owner):
        self.lease_reads += 1


def _offsets(lease_lost=None):
    journal = CountingJournal()
    return journal, EventOffsets(
        journal, "run", "owner", lease_lost=lease_lost or asyncio.Event()
    )


@pytest.mark.asyncio
async def test_a_fast_stream_reads_the_lease_on_a_budget_not_per_event():
    journal, offsets = _offsets()

    events = 400
    started = time.monotonic()
    for _ in range(events):
        await offsets.take()
    elapsed = time.monotonic() - started

    # 原先：除去每 OFFSET_RESERVATION 个事件一次的预留写，其余每事件各查一次库。
    assert journal.lease_reads < events - (events // OFFSET_RESERVATION)
    # 现在：上限由时间决定，与事件数无关——这正是"与吐字速度解耦"的含义。
    assert journal.lease_reads <= int(elapsed / CANCEL_VISIBILITY_SEC) + 2


@pytest.mark.asyncio
async def test_in_process_lease_loss_fences_the_next_event_without_a_query():
    lease_lost = asyncio.Event()
    journal, offsets = _offsets(lease_lost)
    await offsets.take()
    reads_before = journal.lease_reads

    lease_lost.set()

    with pytest.raises(RunLeaseLost):
        await offsets.take()
    assert journal.lease_reads == reads_before


@pytest.mark.asyncio
async def test_a_quiet_gap_forces_the_next_event_back_to_the_journal():
    """别的进程发来的取消只有这条通道能传进来，所以它必须真的会发生。"""
    journal, offsets = _offsets()
    await offsets.take()
    await asyncio.sleep(CANCEL_VISIBILITY_SEC + 0.02)
    reads_before = journal.lease_reads

    await offsets.take()

    assert journal.lease_reads == reads_before + 1


@pytest.mark.asyncio
async def test_the_terminal_event_always_fences_on_an_owned_write():
    """收尾不吃预算：终止 offset 由带租约的写分配，被接管的 worker 到这里必定停下。"""
    journal, offsets = _offsets()
    await offsets.take()
    reads_before = journal.lease_reads

    await offsets.take(terminal=True)

    assert journal.terminal_allocations == 1
    assert journal.lease_reads == reads_before  # 走的是写，不是那条被限频的读


@pytest.mark.asyncio
async def test_offsets_stay_contiguous_across_reservation_boundaries():
    _journal, offsets = _offsets()

    taken = [await offsets.take() for _ in range(OFFSET_RESERVATION * 2 + 5)]

    assert taken == list(range(len(taken)))

"""Capacity slots for one OpenSandbox controller, shared by every backend worker."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Iterable, Optional

from core.foundation.infra.ephemeral import get_ephemeral_state
from core.workspace.sandbox.constants import BOUND_TTL_S


@dataclass(frozen=True)
class Slot:
    state: str
    raw: str
    at: float
    token: Optional[str] = None
    sandbox_id: Optional[str] = None
    grace_s: float = 0.0


def creating_value(token: str) -> str:
    return json.dumps({"s": "creating", "t": token, "at": time.time()})


def orphan_value(token: str, grace_s: float) -> str:
    return json.dumps({"s": "orphan", "t": token, "at": time.time(), "g": grace_s})


def bound_value(sandbox_id: str) -> str:
    return json.dumps({"s": "bound", "id": str(sandbox_id), "at": time.time()})


def parse(raw: Optional[str]) -> Optional[Slot]:
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return Slot(
            state=str(data["s"]), raw=raw, at=float(data["at"]),
            token=data.get("t"), sandbox_id=data.get("id"), grace_s=float(data.get("g") or 0),
        )
    except (ValueError, KeyError, TypeError):
        return Slot(state="unknown", raw=raw, at=0.0)


class SlotLedger:
    """Atomic slot operations; policy (waiting, priority) lives in admission."""

    def __init__(self, controller: str, limit: int) -> None:
        if limit < 1:
            raise ValueError("sandbox capacity must be positive")
        namespace = hashlib.sha256(controller.encode()).hexdigest()[:16]
        self.prefix = f"jx:sandbox:admission:{namespace}:"
        self.limit = limit
        self.ready_key = self.prefix + "ready"
        self.overflow_key = self.prefix + "overflow"
        self.reconcile_key = self.prefix + "reconciling"
        self.fresh_key = self.prefix + "fresh"
        self.periodic_key = self.prefix + "periodic"

    def slot_key(self, index: int) -> str:
        return f"{self.prefix}slot:{index}"

    def reverse_key(self, sandbox_id: str) -> str:
        return f"{self.prefix}of:{sandbox_id}"

    def gate_key(self, index: int) -> str:
        return f"{self.prefix}gate:{index}"

    async def read(self) -> list[tuple[int, Optional[Slot]]]:
        return await self._slots(range(self.limit))

    async def read_all(self) -> list[tuple[int, Optional[Slot]]]:
        """Include slots above limit left behind by a lowered limit."""
        state = get_ephemeral_state()
        indexes = set(range(self.limit))
        for key in await state.keys(self.prefix + "slot:"):
            try:
                indexes.add(int(key.rsplit(":", 1)[1]))
            except ValueError:
                continue
        return await self._slots(sorted(indexes))

    async def _slots(self, indexes: Iterable[int]) -> list[tuple[int, Optional[Slot]]]:
        """The given slots, read in one round trip."""
        keys = {index: self.slot_key(index) for index in indexes}
        found = await get_ephemeral_state().get_many(list(keys.values()))
        return [(index, parse(found.get(key))) for index, key in keys.items()]

    async def claim(self, index: int, value: str, *, ttl: int) -> bool:
        return await get_ephemeral_state().mutate_if({self.slot_key(index): None}, {self.slot_key(index): value}, ttl=ttl)

    async def renew(self, index: int, raw: str, *, ttl: int) -> bool:
        return await get_ephemeral_state().compare_exchange(self.slot_key(index), raw, raw, ttl=ttl)

    async def replace(self, index: int, raw: str, value: str, *, ttl: int) -> bool:
        return await get_ephemeral_state().compare_exchange(self.slot_key(index), raw, value, ttl=ttl)

    async def bind(self, index: int, raw: str, sandbox_id: str) -> bool:
        return await get_ephemeral_state().mutate_if(
            {self.slot_key(index): raw},
            {self.slot_key(index): bound_value(sandbox_id), self.reverse_key(sandbox_id): str(index)},
            ttl=BOUND_TTL_S,
        )

    async def adopt(self, index: int, sandbox_id: str) -> bool:
        return await get_ephemeral_state().mutate_if(
            {self.slot_key(index): None},
            {self.slot_key(index): bound_value(sandbox_id), self.reverse_key(sandbox_id): str(index)},
            ttl=BOUND_TTL_S,
        )

    async def refresh_bound(self, index: int, slot: Slot) -> bool:
        return await get_ephemeral_state().mutate_if(
            {self.slot_key(index): slot.raw},
            {self.slot_key(index): slot.raw, self.reverse_key(slot.sandbox_id): str(index)},
            ttl=BOUND_TTL_S,
        )

    async def move(self, source: int, slot: Slot, target: int) -> bool:
        return await get_ephemeral_state().mutate_if(
            {self.slot_key(source): slot.raw, self.slot_key(target): None},
            {self.slot_key(target): slot.raw, self.reverse_key(slot.sandbox_id): str(target)},
            remove=(self.slot_key(source),),
            ttl=BOUND_TTL_S,
        )

    async def free(self, index: int, slot: Slot) -> bool:
        state = get_ephemeral_state()
        remove = [self.slot_key(index)]
        expected: dict[str, Optional[str]] = {self.slot_key(index): slot.raw}
        if slot.state == "bound" and slot.sandbox_id:
            reverse = self.reverse_key(slot.sandbox_id)
            if await state.get(reverse) == str(index):
                expected[reverse] = str(index)
                remove.append(reverse)
        return await state.mutate_if(expected, {}, remove=tuple(remove), ttl=BOUND_TTL_S)

    async def locate(self, sandbox_id: str) -> Optional[tuple[int, Slot]]:
        raw_index = await get_ephemeral_state().get(self.reverse_key(sandbox_id))
        if raw_index is not None:
            try:
                index = int(raw_index)
            except ValueError:
                index = -1
            slot = parse(await get_ephemeral_state().get(self.slot_key(index)))
            if slot is not None and slot.sandbox_id == str(sandbox_id):
                return index, slot
        for index, slot in await self.read_all():
            if slot is not None and slot.sandbox_id == str(sandbox_id):
                return index, slot
        return None

    async def overflow(self) -> int:
        raw = await get_ephemeral_state().get(self.overflow_key)
        try:
            return max(0, int(raw or 0))
        except ValueError:
            return 0

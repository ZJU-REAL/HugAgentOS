"""Activation pacing per asset layer.

Layers evolve at different speeds: memory in minutes, skills in hours to days,
workflows in days to weeks, ontology on a human cycle. If everything moves at once,
no metric change can be attributed to anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple
from core.evolution.constants import ASSET_MEMORY, ASSET_ONTOLOGY, ASSET_SKILL, ASSET_WORKFLOW

# Asset kinds ordered fast → slow. A change in a fast layer must never cascade into
# a slow one.
LAYER_ORDER = (ASSET_MEMORY, ASSET_SKILL, ASSET_WORKFLOW, ASSET_ONTOLOGY)

DEFAULT_COOLDOWN_S: Dict[str, int] = {
    ASSET_MEMORY: 60,
    ASSET_SKILL: 6 * 3600,
    ASSET_WORKFLOW: 3 * 24 * 3600,
    # Ontology has no automatic cadence at all: it moves when a human moves it.
    ASSET_ONTOLOGY: 14 * 24 * 3600,
}

# Cap on simultaneous activations across all layers in one window. Beyond this,
# attribution for any of them becomes hopeless.
MAX_CONCURRENT_ACTIVATIONS = 3


@dataclass
class RateLimiter:
    """Enforces per-layer cooldowns and cross-layer arbitration."""

    cooldowns: Dict[str, int] = field(default_factory=lambda: dict(DEFAULT_COOLDOWN_S))
    last_activation: Dict[str, datetime] = field(default_factory=dict)
    in_flight: Dict[str, bool] = field(default_factory=dict)
    frozen: bool = False

    def may_activate(
        self,
        layer: str,
        *,
        now: Optional[datetime] = None,
        concurrent_activations: int = 0,
    ) -> Tuple[bool, str]:
        """Whether ``layer`` may activate a change right now."""
        if self.frozen:
            return False, "globally_frozen"

        moment = now or datetime.now(timezone.utc)
        last = self.last_activation.get(layer)
        cooldown = self.cooldowns.get(layer, 3600)
        if last is not None and (moment - last).total_seconds() < cooldown:
            remaining = int(cooldown - (moment - last).total_seconds())
            return False, f"cooldown:{remaining}s"

        # A fast layer must not drag a slow one along behind it.
        index = LAYER_ORDER.index(layer) if layer in LAYER_ORDER else len(LAYER_ORDER)
        for slower in LAYER_ORDER[index + 1 :]:
            if self.in_flight.get(slower):
                return False, f"slower_layer_in_flight:{slower}"

        if concurrent_activations >= MAX_CONCURRENT_ACTIVATIONS:
            return False, "too_many_concurrent_activations"

        return True, ""

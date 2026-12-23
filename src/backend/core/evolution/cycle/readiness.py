"""Whether this deployment can actually run evolution.

Two external dependencies do not fail when missing; evolution quietly does less:

* **Embedding model.** Intent clustering falls back to character n-grams, which are
  blind to paraphrase, and the memory scan skips duplicate and contradiction
  detection.
* **Generator model.** No skill document or prompt fragment can be written, so
  candidates can never be materialised.

Readiness is checked before evolution runs, shown in the console and attached to
every cycle report, so **not ready** is never mistaken for **found nothing**.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from functools import partial
from typing import Any, Dict, List, Optional, Tuple

# Without this, two of the three engines lose their primary path.
REQUIREMENT_EMBEDDING = "embedding"
# Without this, nothing can be written, so nothing can be materialised.
REQUIREMENT_GENERATOR = "generator"


@dataclass
class Requirement:
    key: str
    label: str
    ok: bool
    detail: str = ""
    # What stops working, in the operator's terms rather than the code's.
    impact: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Readiness:
    ready: bool = False
    requirements: List[Requirement] = field(default_factory=list)

    @property
    def blocking(self) -> List[str]:
        return [r.key for r in self.requirements if not r.ok]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ready": self.ready,
            "blocking": self.blocking,
            "requirements": [r.to_dict() for r in self.requirements],
        }


def _check_embedding() -> Requirement:
    """Is an embedding service configured *and* answering?

    A configured-but-unreachable service degrades silently, so this makes one real call.
    """
    requirement = partial(Requirement, key=REQUIREMENT_EMBEDDING, label="向量模型（embedding）")
    try:
        from core.models.embedding import embed_text

        vector = embed_text("能力进化就绪检查", timeout=8.0)
    except Exception as exc:  # noqa: BLE001
        return requirement(
            ok=False,
            detail=str(exc)[:200],
            impact=(
                "意图聚类会退回字面匹配，抓不到「同一件事换个说法问」；"
                "记忆库的近重复与矛盾检测完全不可用。"
                "进化仍会运行，但大概率什么都发现不了。"
            ),
        )
    if not vector:
        return requirement(ok=False, detail="服务有响应但返回了空向量", impact="同上：语义能力不可用。")
    return requirement(ok=True, detail=f"{len(vector)} 维")


def _check_generator() -> Requirement:
    """Is the model that writes skill documents and prompt fragments configured?

    Resolves the configuration instead of calling the model: a generation call costs
    real tokens every time somebody opens the console.
    """
    requirement = partial(Requirement, key=REQUIREMENT_GENERATOR, label="生成模型（技能 / 提示词撰写）")
    impact = "无法撰写技能正文与提示词片段，候选会积压但无法物化。"
    try:
        from core.memory.extractors._base import _resolve_memory_model_config

        base_url, api_key, model_name = _resolve_memory_model_config()
    except Exception as exc:  # noqa: BLE001
        return requirement(ok=False, detail=str(exc)[:200], impact=impact)

    resolved = {"base_url": base_url, "api_key": api_key, "model_name": model_name}
    if missing := [name for name, value in resolved.items() if not value]:
        return requirement(ok=False, detail=f"配置不完整，缺少: {missing}", impact=impact)
    return requirement(ok=True, detail=model_name)


# The embedding probe is a network call and personal cycles run often. Short enough
# that fixing a misconfiguration shows up promptly.
_CACHE_TTL_S = 300.0


def reset_cache() -> None:
    """Drop the cached probe, so a configuration fix is picked up immediately."""
    process_state().cached = None


def check_readiness() -> Readiness:
    """Both dependencies, reported individually because different people fix them."""
    now = time.monotonic()
    state = process_state()
    if state.cached is not None and now - state.cached[0] < _CACHE_TTL_S:
        return state.cached[1]

    requirements = [_check_embedding(), _check_generator()]
    readiness = Readiness(ready=all(r.ok for r in requirements), requirements=requirements)
    state.cached = (now, readiness)
    return readiness


@dataclass
class ReadinessState:
    cached: Optional[Tuple[float, 'Readiness']] = None


_STATE = ReadinessState()


def process_state() -> ReadinessState:
    return _STATE

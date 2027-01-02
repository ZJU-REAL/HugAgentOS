"""Find assets to retire and activations that caused negative transfer."""
from __future__ import annotations
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Sequence
from core.evolution.constants import (
    ACTION_LOWER_EXPOSURE,
    ACTION_RETIRE,
    ACTION_REWRITE,
    ACTION_ROLLBACK,
)

MIN_EXPOSURE_DAYS = 14
MIN_OFFERS_BEFORE_JUDGING = 10
MIN_OPENS_BEFORE_JUDGING = 3
FOLLOW_THROUGH_FLOOR = 0.4
SUCCESS_FLOOR = 0.4

REASON_NEVER_OPENED = "never_opened"
REASON_IGNORED_WHEN_OPENED = "ignored_when_opened"
REASON_LOW_SUCCESS = "low_success_when_opened"
REASON_HARMFUL = "worse_than_without"


@dataclass
class NegativeTransfer:
    asset_id: str
    task_type: str
    before: float
    after: float

    @property
    def delta(self) -> float:
        return self.after - self.before

    def to_dict(self) -> Dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "task_type": self.task_type,
            "before": round(self.before, 4),
            "after": round(self.after, 4),
            "delta": round(self.delta, 4),
        }


def find_retirement_candidates(
    usage: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Assets that are not earning their place, and what to do about each.

    ``usage`` per asset:

    ``offers``
        turns where the skill was selected into the prompt (non-degraded
        selections only).
    ``opens``
        turns where the model actually opened its document. This is the usage
        signal; ``offers`` alone cannot distinguish "never chosen" from "chosen
        and useless".
    ``follow_through``
        of the opens, the fraction where the subsequent tool calls stayed
        inside what the skill declared.
    ``success_rate``
        of the opens, the fraction of turns that succeeded.
    ``uplift``
        success with the skill exposed minus success without it, where a paired
        comparison exists. ``None`` when it does not.
    ``exposure_days``
        how long it has been exposed at all.

    Every judgement here is a *proposal*, because removing a capability produces no
    error, only a slow decline.
    """
    out: List[Dict[str, Any]] = []
    for asset_id, stats in (usage or {}).items():
        if (judgement := _judge(stats)) is not None:
            out.append({"asset_id": asset_id, **asdict(judgement), **stats})
    return out


@dataclass(frozen=True)
class _Judgement:
    reason: str
    action: str
    explanation: str


def _judge(stats: Dict[str, Any]) -> Optional[_Judgement]:
    """What one asset's usage calls for; None while it earns its place or is too new to tell."""
    offers = int(stats.get("offers", 0) or 0)
    opens = int(stats.get("opens", 0) or 0)
    exposure_days = float(stats.get("exposure_days", 0) or 0)
    uplift = stats.get("uplift")

    if uplift is not None and float(uplift) <= -0.05:
        return _Judgement(
            REASON_HARMFUL,
            ACTION_ROLLBACK,
            f"成对比较显示有它反而更差（{float(uplift):+.0%}）——"
            "这是唯一需要立即停止曝光的情况",
        )
    if exposure_days < MIN_EXPOSURE_DAYS:
        return None

    if opens == 0:
        if offers < MIN_OFFERS_BEFORE_JUDGING:
            return None
        # A hand-authored skill has no release record: infinite window.
        since = "一直可用" if exposure_days == float("inf") else f"曝光 {exposure_days:.0f} 天"
        return _Judgement(
            REASON_NEVER_OPENED,
            ACTION_LOWER_EXPOSURE,
            f"已被挂载 {offers} 次、{since}，模型一次都没打开——"
            "多半是描述没写清它解决什么问题，而不是能力本身没用",
        )
    if opens < MIN_OPENS_BEFORE_JUDGING:
        return None

    follow_through = stats.get("follow_through")
    if follow_through is not None and float(follow_through) < FOLLOW_THROUGH_FLOOR:
        return _Judgement(
            REASON_IGNORED_WHEN_OPENED,
            ACTION_REWRITE,
            f"被打开 {opens} 次，但只有 {float(follow_through):.0%} 的情况"
            "后续动作真的照它说的做——文档本身需要重写，不是该退役",
        )
    success_rate = float(stats.get("success_rate", 0.0) or 0.0)
    if success_rate < SUCCESS_FLOOR:
        return _Judgement(
            REASON_LOW_SUCCESS,
            ACTION_RETIRE,
            f"被打开 {opens} 次、照做了，但成功率只有 {success_rate:.0%}",
        )
    return None


def detect_negative_transfer(
    *,
    asset_id: str,
    related_task_types: Sequence[str],
    before: Dict[str, float],
    after: Dict[str, float],
    threshold: float = 0.05,
) -> List[NegativeTransfer]:
    """Find task types that got worse after an activation *and are unrelated to it*.

    A dip on the task the change targeted is a regression its own guardrail catches;
    collateral damage elsewhere is what no single release's guardrail watches.
    """
    related = set(related_task_types)
    findings: List[NegativeTransfer] = []
    for task_type, after_value in (after or {}).items():
        if task_type in related:
            continue
        before_value = (before or {}).get(task_type)
        if before_value is None:
            continue
        if before_value - after_value >= threshold:
            findings.append(
                NegativeTransfer(
                    asset_id=asset_id,
                    task_type=task_type,
                    before=before_value,
                    after=after_value,
                )
            )
    return findings

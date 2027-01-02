"""Decide by keyword what to extract from a turn, and run the chosen extractors side by side.

Identity, preference and task need a cue. Procedures (and the graph) run on every substantive turn:
a convention can be stated in any phrasing, and a regex deciding before the model reads the turn is
exactly how procedures were missed.
"""

from __future__ import annotations

import asyncio
import logging
import re
from enum import Enum

from core.foundation.config.settings import settings
from core.memory.writing.extractors import graph, identity, preference, procedural, task
from core.memory.writing.trajectory import RecentTrajectory

logger = logging.getLogger(__name__)


class ExtractorType(Enum):
    IDENTITY = "identity"
    PREFERENCE = "preference"
    TASK = "task"
    PROCEDURAL = "procedural"
    GRAPH = "graph"


_IDENTITY_CUES = re.compile(
    r"(?:我叫|我是|我在|我负责|我的岗位|我的职务|我的部门|我的处室|"
    r"我的单位|我的公司|我的团队|我的联系方式|我的邮箱|我所在|我来自|我现在在|"
    r"(?:帮我|请|麻烦)?(?:记住|记一下|记录).*?(?:我|部门|处室|单位|岗位|团队|科室)|"
    r"I am|I work|my name|my role|my team|my position|remember that I)",
    re.IGNORECASE,
)
_PREFERENCE_CUES = re.compile(
    r"(?:喜欢|更倾向|更喜欢|偏好|请用|回答时|输出格式|以后|从现在起|"
    r"不要|少说|不用|别用|别再|简洁点|详细点|prefer|从此|always|never)",
    re.IGNORECASE,
)
_TASK_CUES = re.compile(
    r"(?:帮我|接下来|然后|计划|分析|写一份|做一版|生成|输出|整理|先.*再|第一步|第二步|步骤|一起做)",
    re.IGNORECASE,
)

_SUBSTANTIVE_USER_CHARS = 8
_SUBSTANTIVE_ASSISTANT_CHARS = 30


def classify_conversation(user_msg: str, assistant_msg: str) -> set[ExtractorType]:
    """Classify which extractors should run for this turn."""
    if not user_msg or not user_msg.strip():
        return set()

    classes: set[ExtractorType] = set()
    for cue, et in (
        (_IDENTITY_CUES, ExtractorType.IDENTITY),
        (_PREFERENCE_CUES, ExtractorType.PREFERENCE),
        (_TASK_CUES, ExtractorType.TASK),
    ):
        if cue.search(user_msg):
            classes.add(et)

    if (
        len(user_msg.strip()) >= _SUBSTANTIVE_USER_CHARS
        and len((assistant_msg or "").strip()) >= _SUBSTANTIVE_ASSISTANT_CHARS
    ):
        classes.update((ExtractorType.PROCEDURAL, ExtractorType.IDENTITY, ExtractorType.PREFERENCE))
        if settings.memory.graph_enabled:
            classes.add(ExtractorType.GRAPH)
    return classes


_RUNNERS = {
    ExtractorType.IDENTITY: identity,
    ExtractorType.PREFERENCE: preference,
    ExtractorType.TASK: task,
    ExtractorType.PROCEDURAL: procedural,
    ExtractorType.GRAPH: graph,
}


async def run_extractors_with_timeout(
    classes: set[ExtractorType],
    user_message: str,
    assistant_message: str,
    *,
    timeout_s: int = 30,
    trajectory: RecentTrajectory = RecentTrajectory(),
) -> dict[ExtractorType, dict]:
    """Run the matched extractors concurrently, each with its own timeout.

    All or nothing: raises when any of them reached no decision, so the durable job is retried
    instead of quietly losing one kind of memory.
    """

    async def decide(kind: ExtractorType) -> dict:
        # Only the procedural extractor reads beyond the current turn.
        more = (trajectory,) if kind is ExtractorType.PROCEDURAL else ()
        try:
            data = await _RUNNERS[kind].extract(user_message, assistant_message, timeout_s, *more)
        except Exception as exc:
            logger.warning("[extractor:%s] failed: %s", kind.value, exc)
            raise RuntimeError(f"{kind.value} extractor failed: {exc}") from exc
        if data is None:
            raise RuntimeError(f"{kind.value} extractor returned no decision")
        return data

    kinds = list(classes)
    decisions = await asyncio.gather(*map(decide, kinds), return_exceptions=True)
    if failures := [item for item in decisions if isinstance(item, BaseException)]:
        raise RuntimeError("; ".join(str(item) for item in failures))
    return dict(zip(kinds, decisions))

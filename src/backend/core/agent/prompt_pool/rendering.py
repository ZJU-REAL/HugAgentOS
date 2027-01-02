"""Render the active prompt version, or the file defaults, into text."""

from __future__ import annotations

import logging
from typing import Any, Collection, Dict, List, Optional

from core.agent.prompt_pool import files as prompt_files
from core.agent.prompt_pool import kinds as prompt_kinds
from core.agent.prompt_pool import versions as prompt_versions
from core.foundation.config import local_mode
from prompts.constants import SKIP_PARTS
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TURBO_LAST_RESORT = (
    "你是极速查询助手。收到问题后，最多发起 1-2 轮工具调用（同一轮内可并行"
    "调用多个检索工具），拿到结果立即用中文简洁作答，并标注信息来源。"
    "不要使用超出检索范围的工具，不要反复迭代。"
)


def _join_parts(parts: List[Dict[str, Any]], skip: Collection[str]) -> str:
    """启用且非空的段拼成正文，剔除 ``skip`` 里的段。"""
    return "\n\n".join(
        content
        for p in parts
        if p.get("is_enabled", True)
        and (content := (p.get("content") or "").strip())
        and (p.get("part_id") or "").strip() not in skip
    )


def render_active_prompt(
    kind: str, db: Optional[Session] = None, *, skip: Collection[str] = ()
) -> Optional[str]:
    """The active version's text without the parts in ``skip``; None when there is none (caller
    should fall back)."""
    version = prompt_versions.get_active_version(kind, db=db)
    return _join_parts(version.get("parts") or [], skip) or None if version else None


def render_active_prompt_part(
    kind: str, part_id: str, db: Optional[Session] = None
) -> Optional[str]:
    """Return a single named part of the active version (independent prompts).

    Used by distillation and platform-subagent prompts where each part is a standalone
    system prompt (skill_distiller / session_digest / colleague_distiller /
    personal_distiller) rather than a concatenation segment.

    Back-compat: an active version that predates the multi-part layout holds
    exactly one part (the legacy skill_distiller prompt) — only a request for
    ``skill_distiller`` may fall back to it; other part_ids must not silently
    receive the wrong prompt.
    Returns None if no active version / no match (caller falls back to fs).
    """
    version = prompt_versions.get_active_version(kind, db=db)
    parts = version.get("parts") or [] if version else []
    part = next((p for p in parts if p.get("part_id") == part_id), None)
    if part is None and len(parts) == 1 and part_id == "skill_distiller":
        part = parts[0]
    return (part.get("content") or "").strip() or None if part else None


def skipped_parts(kind: str) -> set:
    try:
        if local_mode.local_mode_enabled():
            return SKIP_PARTS.get(kind) or set()
    except Exception:
        logger.debug("local-mode check failed while assembling %s", kind, exc_info=True)
    return set()


def render_kind_segment(
    kind: str, db: Optional[Session] = None, *, fs_fallback: bool = True
) -> str:
    """某个 kind 装配好的正文：DB 激活版本 → 文件系统默认，都没有就返回空串。

    这是「一个 kind 的正文怎么取」的唯一实现——代码执行段、极速模式、任务计划清单
    以及 Config 管理台 ``/v1/admin/prompts/preview`` 的预览都走它，预览与智能体
    实际看到的因此不会漂移。

    文件系统这一步读的就是播种用的那批 md，所以尚未播种的部署渲染出来的，与它之后
    存进库里的是同一份。``fs_fallback=False`` 用于「对话模式」绑定的 kind：绑了个
    空 kind 就该退回默认装配，而不是套用别的 kind 的话术。
    """
    skip = skipped_parts(kind)
    try:
        rendered = render_active_prompt(kind, db=db, skip=skip)
        if rendered:
            return rendered
    except Exception:
        logger.debug("render %s active prompt failed", kind, exc_info=True)
    if not fs_fallback or kind not in prompt_kinds.KIND_SPECS:
        return ""
    return _join_parts(prompt_files.read_fs_parts(kind), skip)


def render_turbo_system_prompt(db: Optional[Session] = None) -> str:
    """极速模式（快速查询）的整份系统提示词。

    极速模式不做常规装配：智能体只带检索类工具，默认提示词的工具/流程段都不适用。
    """
    return render_kind_segment("turbo", db=db) or TURBO_LAST_RESORT


def effective_parts(kind: str, db: Optional[Session] = None) -> List[Dict[str, Any]]:
    """Read the active version, with whole-version filesystem fallback only."""
    try:
        version = prompt_versions.get_active_version(kind, db=db)
    except Exception:
        logger.warning("Prompt version unavailable for %s; using filesystem", kind, exc_info=True)
        version = None
    return version.get("parts", []) if version is not None else prompt_files.read_fs_parts(kind)

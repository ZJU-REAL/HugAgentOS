"""Skill icons, stored in ``ContentBlock(id="skill_icons")`` as ``{skill_id: icon}``.

An icon is ``preset:<key>`` (a key in the frontend's built-in SVG icon library), a
``http(s)://...`` URL, or a ``data:image/...;base64,...`` inline small image.
"""

from __future__ import annotations

import logging
from typing import Dict, Optional

from core.capabilities.constants import MAX_ICON_LEN
from core.foundation.db.models import ContentBlock
from core.foundation.db.revisions import capability_revision
from core.foundation.db.write_locks import reserve_sqlite_writer
from core.foundation.infra.exceptions import BadRequestError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

logger = logging.getLogger(__name__)

ICON_BLOCK_ID = "skill_icons"

# Default icon by marketplace category; values are PRESET keys of the frontend's skillIcons.tsx.
CATEGORY_PRESET: Dict[str, str] = {
    "写作助手": "pen",
    "文档处理": "doc",
    "数据分析": "chart",
    "政策产业": "policy",
    "营销创意": "megaphone",
    "法务合规": "scale",
    "办公效率": "flow",
    "研发效率": "code",
    "社区共享": "book",
    # Historical names, still carried by installed skills and community applications
    "公文写作": "doc",
    "写作润色": "pen",
    "可视化绘图": "flow",
    "创意设计": "image",
    "流程效率": "flow",
    "数据查询": "data",
    "政策服务": "policy",
    "营销策划": "megaphone",
    "财务分析": "finance",
    "知识管理": "book",
    "商业策略": "target",
    "数据安全": "shield",
    "产业分析": "chart",
    "政务服务": "policy",
    "翻译语言": "doc",
    "项目管理": "flow",
}


def preset_for_category(category: Optional[str]) -> str:
    return "preset:" + CATEGORY_PRESET.get((category or "").strip(), "doc")


def _commit_change(db: Session) -> None:
    """Commit an icon write; every worker's cached catalog follows the capability revision.

    The icons share ``content_blocks`` with unrelated rows (the revisions among
    them), so the revision's table watch cannot cover them: the write marks it.
    """
    capability_revision.mark_on_commit(db)
    db.commit()


def _locked_block(db: Session) -> Optional[ContentBlock]:
    """The icon row, held until the commit: all icons share it, so each write merges its own."""
    reserve_sqlite_writer(db)
    return (
        db.query(ContentBlock)
        .filter(ContentBlock.id == ICON_BLOCK_ID)
        .populate_existing()
        .with_for_update()
        .first()
    )


def get_skill_icons(db: Session) -> Dict[str, str]:
    """``{skill_id: icon}``; empty when absent or unreadable."""
    try:
        row = db.query(ContentBlock).filter(ContentBlock.id == ICON_BLOCK_ID).first()
        if row and isinstance(row.payload, dict):
            return dict(row.payload)
    except Exception as exc:  # noqa: BLE001
        logger.debug("get_skill_icons failed: %s", exc)
    return {}


def get_skill_icon(db: Session, skill_id: str) -> str:
    return get_skill_icons(db).get(skill_id, "")


def set_skill_icon(db: Session, skill_id: str, icon: Optional[str]) -> str:
    """Set one skill's icon (empty clears it); returns the stored value."""
    icon = (icon or "").strip()
    if len(icon) > MAX_ICON_LEN:
        raise BadRequestError(
            message=f"图标过大（上限 {MAX_ICON_LEN // 1000}KB），请换更小的图或用内置图标"
        )

    row = _locked_block(db)
    icons = dict(row.payload) if (row and isinstance(row.payload, dict)) else {}
    if icon:
        icons[skill_id] = icon
    else:
        icons.pop(skill_id, None)
    if row is not None:
        row.payload = icons
        flag_modified(row, "payload")
    else:
        db.add(ContentBlock(id=ICON_BLOCK_ID, payload=icons))
    _commit_change(db)
    return icon


def delete_skill_icon(db: Session, skill_id: str) -> None:
    try:
        row = _locked_block(db)
        if row and isinstance(row.payload, dict) and skill_id in row.payload:
            icons = dict(row.payload)
            icons.pop(skill_id, None)
            row.payload = icons
            flag_modified(row, "payload")
            _commit_change(db)
    except Exception as exc:  # noqa: BLE001
        logger.debug("delete_skill_icon failed: %s", exc)

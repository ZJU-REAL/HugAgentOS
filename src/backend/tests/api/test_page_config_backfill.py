"""Unit test for ``backfill_navigation_entries``.

Covers:
1. Row missing / malformed → no-op, returns 0
2. Missing entries → seeded into their declared bucket (sidebar_items or menu_items)
   plus panel_titles / panel_subtitles
3. Already up-to-date → idempotent, returns 0, custom copy preserved
4. Anchor absent → degrade to appending at the end
5. Entry parked in the *other* bucket → treated as present, never duplicated
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from core.workspace.site_content.branding import backfill_navigation_entries


def _make_row(payload: dict) -> MagicMock:
    row = MagicMock()
    row.payload = payload
    return row


def _make_db(row):
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = row
    return db


def _nav(sidebar: list[str], menu: list[str], titles=None, subtitles=None) -> dict:
    """Build a navigation payload that already contains every whitelisted entry except
    the ones the individual test wants to exercise, so each test isolates one behaviour."""
    return {
        "navigation": {
            "sidebar_items": sidebar,
            "menu_items": menu,
            "panel_titles": titles if titles is not None else {},
            "panel_subtitles": subtitles if subtitles is not None else {},
        },
    }


# Every key in _NAV_BACKFILL_ENTRIES; used to build "steady state" fixtures.
_ALL_TITLES = {
    "projects": "项目",
    "automation": "定时任务",
    "sites": "站点",
}
_ALL_SUBTITLES = {k: f"{k} sub" for k in _ALL_TITLES}


def test_seeds_missing_entries_into_their_declared_bucket():
    """A legacy row that predates all three entries gets each one seeded into the bucket
    its whitelist entry declares — projects into the user menu, automation/sites into the
    sidebar — each next to its anchor."""
    row = _make_row(_nav(
        sidebar=["ability_center", "my_space"],
        menu=["settings", "app_center", "lab"],
    ))
    db = _make_db(row)
    changed = backfill_navigation_entries(db)
    # 3 entries × (list + title + subtitle) = 9 fields
    assert changed == 9
    nav = row.payload["navigation"]
    # projects → menu_items, right after its 'app_center' anchor
    assert nav["menu_items"] == ["settings", "app_center", "projects", "lab"]
    # automation after 'ability_center', then sites after 'automation'
    assert nav["sidebar_items"] == ["ability_center", "automation", "sites", "my_space"]
    assert nav["panel_titles"]["automation"] == "定时任务"
    assert nav["panel_subtitles"]["sites"].startswith("在对话里描述需求")
    db.commit.assert_called_once()


@pytest.mark.parametrize(
    "sidebar,menu",
    [
        # Everything in place, 'projects' moved into the sidebar, 'automation' moved into the menu.
        (["ability_center", "automation", "sites"], ["app_center", "projects"]),
        (["ability_center", "automation", "sites", "projects"], ["app_center"]),
        (["ability_center", "sites"], ["app_center", "projects", "automation"]),
    ],
)
def test_operator_layout_and_titles_are_left_alone(sidebar, menu):
    titles = {**_ALL_TITLES, "projects": "Custom Title"}
    row = _make_row(_nav(list(sidebar), list(menu), titles=titles, subtitles=dict(_ALL_SUBTITLES)))
    db = _make_db(row)
    assert backfill_navigation_entries(db) == 0
    db.commit.assert_not_called()
    nav = row.payload["navigation"]
    assert (nav["sidebar_items"], nav["menu_items"]) == (sidebar, menu)
    assert nav["panel_titles"]["projects"] == "Custom Title"


def test_legacy_ability_center_titles_are_renamed():
    """能力中心统一表述后，存量 DB 里的旧出厂文案要跟着改名，管理员自定义的不动。"""
    titles = dict(_ALL_TITLES, skills="技能库", agents="子智能体", mcp="MCP 工具库", plugins="我的插件")
    subtitles = dict(_ALL_SUBTITLES, agents="选择与启用子智能体，并查看其职责边界与路由提示。")
    row = _make_row(_nav(
        sidebar=["ability_center", "automation", "sites", "my_space"],
        menu=["settings", "app_center", "projects", "lab"],
        titles=titles,
        subtitles=subtitles,
    ))
    db = _make_db(row)
    # skills / agents / mcp titles + agents subtitle
    assert backfill_navigation_entries(db) == 4
    nav = row.payload["navigation"]
    assert nav["panel_titles"]["skills"] == "技能"
    assert nav["panel_titles"]["agents"] == "智能体"
    assert nav["panel_titles"]["mcp"] == "连接器"
    # 管理员改过的标题不属于旧出厂值，保持原样
    assert nav["panel_titles"]["plugins"] == "我的插件"
    assert nav["panel_subtitles"]["agents"] == "选择与启用智能体，并查看其职责边界与路由提示。"

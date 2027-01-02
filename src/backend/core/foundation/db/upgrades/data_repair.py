"""一次性数据订正：把误存进用户数据里的内部文本清掉。

这里的函数由 alembic 迁移调用（主仓链与 CE overlay 链各有一条），逻辑只写一份。
"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone

import sqlalchemy as sa
from core.foundation.db.upgrades._sqlite_ddl import table_names
from core.foundation.db.upgrades.chat_state_repair import repair_chat_state
from core.foundation.db.upgrades.json_null_upgrade import clear_json_nulls
from core.foundation.db.upgrades.model_steps_upgrade import canonicalize_stored_model_steps
from core.foundation.db.upgrades.retired_indexes import drop_retired_indexes

# 站点会话的建站 / 编辑规则曾由前端拼在用户消息尾部一起上行，于是原样落进
# ``chat_messages.content``。拼接格式固定：两个换行 + 下面两个开头之一，方括号块收在消息末尾。
_SITE_HINT_MARKERS = (
    "\n\n[系统提示：这是「站点建站」会话。",
    "\n\n[系统提示：这是「站点编辑」会话。",
)


def strip_site_mode_hint_from_user_messages(conn: sa.engine.Connection) -> int:
    """删掉历史用户消息尾部残留的站点规则（现由 site-builder 技能提供），返回订正条数。

    只截掉规则那一段，用户自己打的字原样保留。
    """
    rows = conn.execute(
        sa.text(
            "SELECT message_id, content FROM chat_messages "
            "WHERE role = 'user' AND content LIKE :pattern"
        ),
        {"pattern": "%[系统提示：这是「站点%会话。%"},
    ).fetchall()

    repaired = 0
    for message_id, content in rows:
        text = content or ""
        offsets = [text.index(m) for m in _SITE_HINT_MARKERS if m in text]
        if not offsets:
            continue
        cut = min(offsets)
        # cut == 0 意味着整条消息只有规则、没有用户原话，那不是拼接出来的消息，不动它。
        if cut == 0 or not text.rstrip().endswith("]"):
            continue
        conn.execute(
            sa.text("UPDATE chat_messages SET content = :content WHERE message_id = :mid"),
            {"content": text[:cut].rstrip(), "mid": message_id},
        )
        repaired += 1
    return repaired


def edit_desktop_prompt_versions(conn: sa.engine.Connection, edit) -> int:
    """Run ``edit(version)`` on every saved desktop prompt version and store the document
    when any call reports a change. Returns the sum of what ``edit`` returned."""
    blocks = sa.table("content_blocks", sa.column("id", sa.String), sa.column("payload", sa.JSON))
    payload = conn.execute(
        sa.select(blocks.c.payload).where(blocks.c.id == "prompt_versions")
    ).scalar_one_or_none()
    if not isinstance(payload, dict):
        return 0
    updated = deepcopy(payload)
    changed = sum(
        edit(version) for version in updated.get("versions", []) if version.get("kind") == "desktop"
    )
    if changed:
        conn.execute(
            blocks.update().where(blocks.c.id == "prompt_versions").values(payload=updated)
        )
    return changed


def remove_desktop_site_prompt_parts(conn: sa.engine.Connection) -> int:
    """Retire site-only parts once; preserve other versions and custom project text."""
    retired = {"site_mode", "site_records", "site_lookup_failed"}
    # Exact legacy stock paragraph only; never rewrite administrator prose.
    legacy_project_line = (
        "建站在本地项目真实目录下的 sites/<站点名>/ 编写源码。"
        "编辑已有站点先读取当前站点的 source_dir 并原地修改；"
        "构建后 publish_site 的 src_dir 指向构建产物、source_dir 指向项目源码。"
    )
    legacy_project_lines = {
        legacy_project_line,
        "越出授权目录的操作与危险命令受本机权限策略约束；文件工具修改前的快照可用于回滚。",
    }

    def edit(version) -> bool:
        original = version.get("parts", [])
        parts = [part for part in deepcopy(original) if part.get("part_id") not in retired]
        for part in parts:
            if part.get("part_id") != "project":
                continue
            content = part.get("content", "")
            part["content"] = "".join(
                line
                for line in content.splitlines(keepends=True)
                if line.strip() not in legacy_project_lines
            )
        if parts == original:
            return False
        version["parts"] = parts
        return True

    return edit_desktop_prompt_versions(conn, edit)


# Where capability bits are stored: (table, key column, JSON column, grant-only).
# Roles store granted bits only (``True``); users and teams store explicit ``True``/``False``.
_CAPABILITY_STORES = (
    ("users_shadow", "user_id", "metadata", False),
)


def _rewrite_capabilities(conn: sa.engine.Connection, change, stores=_CAPABILITY_STORES) -> int:
    """Store ``change(bits, grant_only)`` for every row where it returns a dict.

    Tables this edition lacks (CE has no teams or roles) are skipped. Returns rows changed.
    """
    tables = table_names(conn)
    changed = 0
    for table, key, column, grant_only in stores:
        if table not in tables:
            continue
        target = sa.table(table, sa.column(key), sa.column(column, sa.JSON))
        for row_key, raw in conn.execute(sa.select(target.c[key], target.c[column])).fetchall():
            bits = change(json.loads(raw) if isinstance(raw, str) else raw, grant_only)
            if bits is not None:
                conn.execute(target.update().where(target.c[key] == row_key).values({column: bits}))
                changed += 1
    return changed


def copy_permission_bit(conn: sa.engine.Connection, source: str, target_bit: str) -> int:
    """Seed a newly split capability bit from the bit it was split from (see ``copy_permission_bits``)."""
    return copy_permission_bits(conn, ((source, target_bit),))


def copy_permission_bits(conn: sa.engine.Connection, pairs) -> int:
    """Seed newly split capability bits from the bits they were split from.

    For each ``(source, target_bit)`` pair: wherever ``source`` was configured (personal,
    team or role) and ``target_bit`` is not yet set, ``target_bit`` gets the same value, so
    nobody gains or loses access on upgrade. Returns rows changed.
    """

    def copy(value, grant_only):
        if not isinstance(value, dict):
            return None
        added = {}
        for source, target_bit in pairs:
            bit = value.get(source)
            if target_bit in value or not isinstance(bit, bool) or (grant_only and not bit):
                continue
            added[target_bit] = bit
        return {**value, **added} if added else None

    return _rewrite_capabilities(conn, copy)


def merge_permission_bit(
    conn: sa.engine.Connection, source: str, target_bit: str, *, keep_refusals: bool = False
) -> int:
    """Fold a retired capability bit into the bit that replaces it.

    Wherever ``source`` is granted (personal, team or role), ``target_bit`` becomes
    granted too, so nobody who had ``source`` loses access; then ``source`` is removed
    from every layer. ``keep_refusals`` leaves an explicit ``False`` in ``target_bit`` alone:
    where this runs long after the release that retired ``source``, an administrator may have
    decided it since. Returns rows changed.
    """

    def merge(value, _grant_only):
        if not isinstance(value, dict) or source not in value:
            return None
        merged = {k: v for k, v in value.items() if k != source}
        if value[source] is True and not (keep_refusals and value.get(target_bit) is False):
            merged[target_bit] = True
        return merged

    return _rewrite_capabilities(conn, merge)


def grant_bit_to_all_roles(conn: sa.engine.Connection, bit: str) -> int:
    """Grant a new default-on capability bit to every existing role.

    A user configured "by role" gets only what their roles grant, so a new bit whose
    system default is on would otherwise switch off for them on upgrade. Roles that
    already carry the key are left alone.
    """

    def grant(value, _grant_only):
        value = value if isinstance(value, dict) else {}
        return None if bit in value else {**value, bit: True}

    return _rewrite_capabilities(conn, grant, (("roles", "role_id", "permissions", True),))


def copy_lab_permission_to_sites(conn: sa.engine.Connection) -> int:
    """Seed the new ``sites_enabled`` bit from ``lab_enabled`` wherever lab was configured."""
    return copy_permission_bit(conn, "lab_enabled", "sites_enabled")


MARKET_PERMISSION_SPLIT = (
    ("can_add_skill", "can_install_market_skill"),
    ("can_add_mcp", "can_install_market_mcp"),
)
PLUGIN_AGENT_MARKET_SPLIT = (
    ("can_import_plugin", "can_install_market_plugin"),
    ("can_add_agent", "can_install_market_agent"),
)


def _repair_chat_state(conn: sa.engine.Connection) -> None:
    if "chat_compaction_states" in table_names(conn):
        repair_chat_state(conn)


def _strip_site_hints(conn: sa.engine.Connection) -> None:
    if "chat_messages" in table_names(conn):
        strip_site_mode_hint_from_user_messages(conn)


_RETIRED_PLAN_MESSAGE = "执行计划类型的定时任务已下线，请改用提示词重新创建任务"


def _disable_plan_automations(conn: sa.engine.Connection) -> None:
    if "scheduled_tasks" in table_names(conn):
        conn.execute(
            sa.text(
                "UPDATE scheduled_tasks SET status = 'disabled', next_run_at = NULL, "
                "manual_trigger_at = NULL, last_error = :message "
                "WHERE task_type = 'plan' AND status <> 'disabled'"
            ),
            {"message": _RETIRED_PLAN_MESSAGE},
        )


# Frozen at shipping time, as every migration rule: low to high.
_REASONING_LEVEL_ORDER = ("low", "medium", "high", "xhigh", "max")


def order_reasoning_levels(conn: sa.engine.Connection) -> int:
    """Put each model's thinking levels in order, once; returns the rows changed.

    An earlier model form saved them in the order they were clicked, and menus show the
    stored order. Writes now store them in order (``ordered_reasoning_config``).
    """
    if "model_providers" not in table_names(conn):
        return 0
    models = sa.table(
        "model_providers", sa.column("provider_id"), sa.column("extra_config", sa.JSON)
    )
    changed = 0
    for provider_id, extra in conn.execute(sa.select(models)).fetchall():
        levels = (extra or {}).get("reasoning_effort_levels")
        if not levels:
            continue
        ordered = sorted(levels, key=lambda level: _REASONING_LEVEL_ORDER.index(level["key"]))
        if ordered != levels:
            conn.execute(
                models.update()
                .where(models.c.provider_id == provider_id)
                .values(extra_config={**extra, "reasoning_effort_levels": ordered})
            )
            changed += 1
    return changed


# SQLite twins of alembic data migrations, in migration order. One marker per migration, so a
# database that already ran an earlier step still runs the later ones.
_ONCE_STEPS = (
    ("data-repair:mktperm01", lambda conn: copy_permission_bits(conn, MARKET_PERMISSION_SPLIT)),
    ("data-repair:mktperm02", lambda conn: copy_permission_bits(conn, PLUGIN_AGENT_MARKET_SPLIT)),
    ("data-repair:evoperm01", lambda conn: grant_bit_to_all_roles(conn, "can_use_evolution")),
    ("data-repair:modeperm01", lambda conn: grant_bit_to_all_roles(conn, "can_switch_chat_mode")),
    (
        "data-repair:memperm01",
        lambda conn: copy_permission_bit(conn, "can_use_evolution", "can_use_memory"),
    ),
    ("data-repair:stepscanon01", canonicalize_stored_model_steps),
    ("data-repair:indexslim01", drop_retired_indexes),
    # Added after the releases that shipped them, so an upgraded database runs them late.
    ("data-repair:sitehint01", _strip_site_hints),
    ("data-repair:sitesperm01", copy_lab_permission_to_sites),
    ("data-repair:planretire", _disable_plan_automations),
    (
        "data-repair:consoleperm01",
        lambda conn: merge_permission_bit(
            conn, "can_content_manage", "can_system_config", keep_refusals=True
        ),
    ),
    ("data-repair:fixschema01", clear_json_nulls),
    ("data-repair:chatstate01", _repair_chat_state),
    ("data-repair:effortorder01", order_reasoning_levels),
)


def run_data_repairs_once(conn: sa.engine.Connection) -> bool:
    """Run the ``_ONCE_STEPS`` not yet run on this SQLite database (which skips alembic).

    Each step is recorded by a ``content_blocks`` marker: copying a permission bit on every
    start would undo an administrator who later sets it back to "follow". Returns True when
    any step ran.
    """
    tables = table_names(conn)
    if "content_blocks" not in tables or "users_shadow" not in tables:
        return False
    blocks = sa.table(
        "content_blocks",
        sa.column("id"),
        sa.column("payload", sa.JSON),
        sa.column("updated_at"),
        sa.column("updated_by"),
    )
    ran = False
    for marker, step in _ONCE_STEPS:
        if conn.execute(sa.select(blocks.c.id).where(blocks.c.id == marker)).first():
            continue
        step(conn)
        # Two processes starting together may both get here; the copy is idempotent, so the
        # loser of the marker insert just carries on instead of failing startup.
        try:
            with conn.begin_nested():
                conn.execute(
                    blocks.insert().values(
                        id=marker,
                        payload={"done": True},
                        updated_at=datetime.now(timezone.utc),
                        updated_by="data_repair",
                    )
                )
        except sa.exc.IntegrityError:
            continue
        ran = True
    return ran

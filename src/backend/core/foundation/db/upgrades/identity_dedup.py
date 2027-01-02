"""合并同一个用户中心身份下重复的影子用户，为 ``users_shadow`` 的唯一约束扫清障碍。

没有唯一约束时，"先查后建"在并发下会各建一行；会话、生成物、记忆全部挂在 ``user_id``
上，同一个人被认到不同的行，看起来就像"数据被清空了"。

保留最早建的那一行（与查询排序一致，合并前后认到同一行），其余行的引用整体改指过去。
引用按库里**实际存在**的列扫出来，不写死表名：所有指向 ``users_shadow`` 的外键列，加上没有
声明外键、但存着用户编号的列（见 ``_USER_ID_COLUMNS``）。漏掉一列的代价很大——项目、渠道
机器人的归属列是级联外键，没改指就会随重复用户一起被删。

改指撞上唯一键时逐行处理：同名项目、同名文件改名保留，其余（每用户一份的设置、账号）以保留
行那份为准。**任何一行被删之前都会先落盘备份**：备份在提交之前写，写不成功就抛错回滚，宁可
留着重复也不无备份地动用户数据。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional

from core.foundation.config import settings as config
from core.foundation.config.data_dir import local_data_dir
from core.foundation.db.revisions import access_revision
from core.foundation.db.upgrades._sqlite_ddl import connection_scope
from sqlalchemy import String, bindparam, inspect, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

logger = logging.getLogger(__name__)

UNIQUE_INDEX_NAME = "uq_users_shadow_user_center_id"


# 存着用户编号、但不一定声明外键的列名。用户编号全局唯一，列里的值等于被合并的编号就是那个人，
# 所以按列名匹配不会误改同名列里的其他内容（用户名、"system" 之类）。
_USER_ID_COLUMNS = frozenset(
    {
        "user_id",
        "owner_user_id",
        "source_user_id",
        "target_user_id",
        "local_user_id",
        "owner_id",
        "principal_id",
        "actor_id",
        "reviewer_id",
        "actor",
        "subject",
        "created_by",
        "updated_by",
        "approved_by",
        "reviewed_by",
        "rejected_by",
        "requested_by",
        "installed_by",
        "granted_by",
        "verified_by",
        "chosen_by",
        "used_by",
    }
)
# 撞了同名唯一键就改名保留的内容：表 → (名称列, 名称后缀的写法)。
_RENAMED_ON_CONFLICT = {
    "projects": ("name", " ({})"),
    "artifacts": ("filename", " ({})"),
    "chat_modes": ("slug", "-{}"),
}
_NAME_CHARS = 64  # 三张表里最短的名称列也放得下
_PAIRS_PER_STATEMENT = 200


def default_backup_dir() -> Path:
    """备份目录：本机版在数据根下，服务端在存储卷里（容器重建后仍在）。"""
    if config.settings.deploy.is_local:
        return local_data_dir() / "backups"
    return config.settings.storage.root / "migration-backups"


def _expanding(sql: str) -> Any:
    return text(sql).bindparams(bindparam("ids", expanding=True))


def _duplicate_groups(connection: Connection) -> Dict[str, List[str]]:
    """``{user_center_id: [user_id, ...]}``，每组按查询用的同一套排序排列（首个即保留行）。"""
    rows = connection.execute(
        text(
            "SELECT user_center_id, user_id FROM users_shadow "
            "WHERE user_center_id IS NOT NULL AND user_center_id <> '' "
            "AND user_center_id IN ("
            "    SELECT user_center_id FROM users_shadow "
            "    WHERE user_center_id IS NOT NULL AND user_center_id <> '' "
            "    GROUP BY user_center_id HAVING COUNT(*) > 1"
            ") "
            "ORDER BY user_center_id, created_at, user_id"
        )
    ).mappings()
    groups: Dict[str, List[str]] = {}
    for row in rows:
        groups.setdefault(str(row["user_center_id"]), []).append(str(row["user_id"]))
    return groups


class _References:
    """库里引用用户的列，以及表之间的级联外键（反射一次，整个合并共用）。"""

    def __init__(self, connection: Connection):
        inspector = inspect(connection)
        columns = {key[1]: value for key, value in inspector.get_multi_columns().items()}
        self.user_columns: List[tuple[str, str]] = []
        self.cascades: Dict[str, List[tuple[str, List[str], List[str]]]] = {}
        found = set()
        for (_, table_name), foreign_keys in inspector.get_multi_foreign_keys().items():
            for key in foreign_keys:
                target = key["referred_table"]
                pairs = list(zip(key["constrained_columns"], key["referred_columns"]))
                if target == "users_shadow":
                    found.update((table_name, own) for own, other in pairs if other == "user_id")
                elif (key.get("options") or {}).get("ondelete", "").upper() == "CASCADE":
                    self.cascades.setdefault(target, []).append(
                        (table_name, key["constrained_columns"], key["referred_columns"])
                    )
        for table_name, items in columns.items():
            found.update(
                (table_name, item["name"])
                for item in items
                if item["name"] in _USER_ID_COLUMNS and isinstance(item["type"], String)
            )
        self.user_columns = sorted(item for item in found if item[0] != "users_shadow")


def _rows_for(connection: Connection, table_name: str, user_ids: List[str]) -> List[Dict[str, Any]]:
    quoted = connection.dialect.identifier_preparer.quote(table_name)
    result = connection.execute(
        _expanding(f"SELECT * FROM {quoted} WHERE user_id IN :ids"), {"ids": user_ids}
    ).mappings()
    return [dict(row) for row in result]


def _free_name(name: str, user_id: str, tag_format: str, *, is_file: bool) -> str:
    """改名后仍认得出原名，并带上原账号编号的末尾，保证不再相撞。"""
    path = PurePosixPath(name)
    suffix = path.suffix if is_file else ""
    stem = name[: -len(suffix)] if suffix else name
    tag = tag_format.format(user_id[-8:])
    return stem[: _NAME_CHARS - len(tag) - len(suffix)] + tag + suffix


class _Merge:
    """把一批重复用户的引用改指到保留行。"""

    def __init__(self, connection: Connection, winner_of: Dict[str, str], report, removed_rows):
        self.connection = connection
        self.winner_of = winner_of
        self.report = report
        self.removed_rows = removed_rows
        self.quote = connection.dialect.identifier_preparer.quote
        self.references = _References(connection)
        # 物理行号能指认任何一行，包括主键里就含有用户编号的表。
        self.postgres = connection.dialect.name == "postgresql"
        self.row_id = "ctid" if self.postgres else "rowid"
        self.row_match = "ctid = CAST(:row AS tid)" if self.postgres else "rowid = :row"

    def _count(self, kind: str, table_name: str, rows: int) -> None:
        if rows:
            self.report[kind][table_name] = self.report[kind].get(table_name, 0) + rows

    def repoint_all(self) -> None:
        losers = list(self.winner_of)
        for table_name, column in self.references.user_columns:
            for start in range(0, len(losers), _PAIRS_PER_STATEMENT):
                self._repoint(table_name, column, losers[start : start + _PAIRS_PER_STATEMENT])

    def _repoint(self, table_name: str, column: str, losers: List[str]) -> None:
        table, col = self.quote(table_name), self.quote(column)
        cases = " ".join(f"WHEN :l{i} THEN :w{i}" for i in range(len(losers)))
        params: Dict[str, Any] = {"ids": losers}
        for i, loser in enumerate(losers):
            params[f"l{i}"], params[f"w{i}"] = loser, self.winner_of[loser]
        try:
            with self.connection.begin_nested():
                result = self.connection.execute(
                    _expanding(
                        f"UPDATE {table} SET {col} = CASE {col} {cases} END WHERE {col} IN :ids"
                    ),
                    params,
                )
            self._count("repointed", table_name, result.rowcount)
        except IntegrityError:
            for loser in losers:
                self._repoint_row_by_row(table_name, column, loser)

    def _repoint_row_by_row(self, table_name: str, column: str, loser: str) -> None:
        """只有真正相撞的行改名或删除，同一个人的其他行照常改指。"""
        table, col = self.quote(table_name), self.quote(column)
        lock = " FOR UPDATE" if self.postgres else ""
        rows = (
            self.connection.execute(
                text(
                    f"SELECT {self.row_id} AS physical_row, * FROM {table} WHERE {col} = :id{lock}"
                ),
                {"id": loser},
            )
            .mappings()
            .all()
        )
        for row in rows:
            row = dict(row)
            where = {"row": row.pop("physical_row"), "winner": self.winner_of[loser]}
            if self._try_update(
                f"UPDATE {table} SET {col} = :winner WHERE {self.row_match}", where
            ):
                self._count("repointed", table_name, 1)
                continue
            name_column, tag_format = _RENAMED_ON_CONFLICT.get(table_name, (None, ""))
            if name_column and self._try_update(
                f"UPDATE {table} SET {col} = :winner, {self.quote(name_column)} = :name "
                f"WHERE {self.row_match}",
                {
                    **where,
                    "name": _free_name(
                        str(row[name_column]), loser, tag_format, is_file=table_name == "artifacts"
                    ),
                },
            ):
                self._count("renamed", table_name, 1)
                continue
            self._drop_row(table_name, row, where["row"])

    def _try_update(self, statement: str, params: Dict[str, Any]) -> bool:
        try:
            with self.connection.begin_nested():
                self.connection.execute(text(statement), params)
            return True
        except IntegrityError:
            return False

    def _drop_row(self, table_name: str, row: Dict[str, Any], physical_row: Any) -> None:
        """保留行已有等价记录（每用户一份的表）。先把重复那份收进备份再删。"""
        for child, own, other in self.references.cascades.get(table_name, ()):
            match = " AND ".join(f"{self.quote(c)} = :c{i}" for i, c in enumerate(own))
            params = {f"c{i}": row[name] for i, name in enumerate(other)}
            if self.connection.execute(
                text(f"SELECT 1 FROM {self.quote(child)} WHERE {match} LIMIT 1"), params
            ).first():
                raise RuntimeError(
                    f"Duplicate users both own a {table_name} row and the one to drop still has "
                    f"{child} rows. Nothing was merged: move or remove them, then retry. Row: {params}"
                )
        self.removed_rows.setdefault(table_name, []).append(row)
        self.connection.execute(
            text(f"DELETE FROM {self.quote(table_name)} WHERE {self.row_match}"),
            {"row": physical_row},
        )
        self._count("dropped", table_name, 1)


def _write_backup(backup_dir: Path, payload: Dict[str, Any]) -> str:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = backup_dir / f"users_shadow_merge_{stamp}.json"
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    return str(path)


def merge_duplicate_user_shadows(
    bind: Engine | Connection,
    *,
    backup_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """合并重复影子用户；唯一约束已在位或没有重复时不写任何东西，备份写不成功会抛错回滚。"""
    report: Dict[str, Any] = {
        "groups": 0,
        "removed_user_ids": [],
        "repointed": {},
        "renamed": {},
        "dropped": {},
        "backup_path": None,
    }
    backup_dir = backup_dir or default_backup_dir()
    with connection_scope(bind) as connection:
        inspector = inspect(connection)
        if not inspector.has_table("users_shadow"):
            return report
        # 唯一索引一旦在位，重复就不可能再出现——省掉每次启动的全表分组扫描。
        if any(
            index.get("name") == UNIQUE_INDEX_NAME
            for index in inspector.get_indexes("users_shadow")
        ):
            return report

        groups = _duplicate_groups(connection)
        if not groups:
            return report

        winner_of = {loser: user_ids[0] for user_ids in groups.values() for loser in user_ids[1:]}
        losers = list(winner_of)
        report["groups"] = len(groups)

        backup: Dict[str, Any] = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "groups": groups,
            "removed_rows": {"users_shadow": _rows_for(connection, "users_shadow", losers)},
        }

        _Merge(connection, winner_of, report, backup["removed_rows"]).repoint_all()

        connection.execute(
            _expanding("DELETE FROM users_shadow WHERE user_id IN :ids"), {"ids": losers}
        )
        report["removed_user_ids"] = sorted(losers)
        # 会话、成员、设置都换了归属：让运行中的智能体在下一次工具调用时重新核对授权。
        access_revision.bump_now(connection)
        # 备份放在最后写：此时才知道所有要删的行。
        report["backup_path"] = _write_backup(backup_dir, backup)

    logger.warning(
        "Merged duplicate user shadows: groups=%s removed=%s repointed=%s renamed=%s dropped=%s backup=%s",
        report["groups"],
        report["removed_user_ids"],
        report["repointed"],
        report["renamed"],
        report["dropped"],
        report["backup_path"],
    )
    return report

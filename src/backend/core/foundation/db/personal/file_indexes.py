"""The unique indexes behind "one live personal file per directory and name".

The models declare them, so nothing here may import a model; ``file_names`` checks the
same rule before a write.
"""

from core.foundation.db import (
    edition,  # read when called: the community edition module imports this one
)
from core.foundation.db.constants import PERSONAL_FILE_INDEX_NAMES, PERSONAL_FILE_INDEXES
from fastapi import HTTPException
from sqlalchemy import Index, event, text
from sqlalchemy.engine import Engine

# SQLite names the columns of a violated index, not the index.
_SQLITE_VIOLATIONS = tuple(
    "UNIQUE constraint failed: " + ", ".join(f"artifacts.{column}" for column in columns)
    for _name, columns, _predicate in PERSONAL_FILE_INDEXES
)


def personal_file_indexes(*, enterprise=False):
    scope = edition.personal_index_scope(enterprise)
    return tuple(
        Index(
            name,
            *columns,
            unique=True,
            postgresql_where=text(scope + predicate),
            sqlite_where=text(scope + predicate),
        )
        for name, columns, predicate in PERSONAL_FILE_INDEXES
    )


def conflict():
    return HTTPException(409, "目标文件夹已存在同名文件；请修改原文件，不能新建同名文件。")


@event.listens_for(Engine, "handle_error", retval=True)
def translate_personal_name_conflict(context):
    error = context.original_exception
    constraint = getattr(getattr(error, "diag", None), "constraint_name", None)
    if constraint in PERSONAL_FILE_INDEX_NAMES or str(error) in _SQLITE_VIOLATIONS:
        return conflict()

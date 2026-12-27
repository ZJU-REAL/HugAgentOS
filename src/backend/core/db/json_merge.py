"""Change single top-level keys of a JSON document in the database.

Many features keep their own keys in one shared document (a user's, a chat's or a message's
``metadata``). Reading it, changing a key in Python and writing the whole document back drops
whatever another request changed in between. :func:`merge_json` changes only the named keys, in
one UPDATE. When the new value depends on the stored one, lock the row first
(``with_for_update()`` with ``populate_existing()``) and compute it under the lock.
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session


def merge_json(db: Session, column: Any, where: Any, patch: Mapping[str, Any], *, remove: Iterable[str] = ()) -> int:
    """Set the keys of ``patch`` and drop those of ``remove`` in the matching rows' ``column``.

    ``column`` is the model attribute (``UserShadow.extra_data``). Returns the number of rows; the
    caller commits, and refreshes an instance it already holds. A missing or JSON ``null``
    document counts as empty.
    """
    target = column.property.columns[0]
    dropped = [key for key in remove if key not in patch]
    if not patch and not dropped:
        return 0
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        stored = sa.cast(target, JSONB)  # a few older tables hold json, which has no operators
        document = sa.case((sa.func.jsonb_typeof(stored) == "object", stored), else_=sa.literal({}, JSONB))
        for key in dropped:
            document = document.op("-", return_type=JSONB)(sa.literal(key, sa.Text))
        merged = document.op("||", return_type=JSONB)(sa.literal(dict(patch), JSONB))
    elif dialect == "sqlite":
        merged = sa.case((sa.func.json_type(target) == "object", target), else_=sa.text("'{}'"))
        if dropped:
            merged = sa.func.json_remove(merged, *(_path(key) for key in dropped))
        if patch:
            values = (sa.func.json(json.dumps(value, ensure_ascii=False)) for value in patch.values())
            merged = sa.func.json_set(merged, *(part for pair in zip(map(_path, patch), values) for part in pair))
    else:
        raise NotImplementedError(f"merge_json does not support {dialect}")
    db.flush()  # pending changes of this session come first; autoflush is off
    # Through the mapped class, not the table: what watches ORM writes (the access revision, open
    # pages, claim loops) must hear of this one too.
    statement = sa.update(column.class_).where(where).values({column: merged})
    return db.execute(statement, execution_options={"synchronize_session": False}).rowcount


def _path(key: str) -> str:
    if '"' in key:
        raise ValueError("a JSON key with a double quote cannot be addressed in SQLite")
    return f'$."{key}"'

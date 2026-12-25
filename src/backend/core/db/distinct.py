"""Distinct values of an indexed column without reading the whole index.

``SELECT DISTINCT`` visits every row; a log table has hundreds of thousands of rows and a few
dozen tool names. This walks the index instead: the smallest value, then the smallest value
above it, and so on, one lookup per distinct value.
"""

from __future__ import annotations

from typing import Any, List

from sqlalchemy import func, select
from sqlalchemy.orm import Session


def distinct_values(db: Session, column) -> List[Any]:
    """The non-null values of ``column``, ascending. The column must lead an index."""
    walk = select(func.min(column).label("value")).cte("distinct_values", recursive=True)
    following = (
        select(func.min(column)).where(column > walk.c.value).correlate(walk).scalar_subquery()
    )
    walk = walk.union_all(select(following).where(walk.c.value.isnot(None)))
    return list(db.scalars(select(walk.c.value).where(walk.c.value.isnot(None))))

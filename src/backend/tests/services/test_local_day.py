"""Statistics by day count the hours before 08:00 on the day people lived them."""

from datetime import datetime, timezone

import pytest
from core.foundation.db.engine import Base
from core.foundation.db.models import UserShadow
from core.foundation.db.statistics import local_day
from sqlalchemy import func
from sqlalchemy.orm import sessionmaker
from tests.postgres_support import engine_for


@pytest.mark.parametrize("kind", ["sqlite", "postgresql"])
def test_days_start_at_local_midnight(kind, tmp_path):
    with engine_for(kind, tmp_path) as engine:
        Base.metadata.create_all(engine)
        with sessionmaker(engine)() as db:
            for user_id, hour in (
                ("a", 15),
                ("b", 16),
                ("c", 23),
            ):  # 23:00, 00:00 and 07:00 in Beijing
                db.add(
                    UserShadow(
                        user_id=user_id,
                        username=user_id,
                        created_at=datetime(2026, 3, 1, hour, tzinfo=timezone.utc),
                    )
                )
            db.commit()
            day = local_day(db, UserShadow.created_at)
            rows = db.query(day, func.count()).group_by(day).order_by(day).all()
    assert [(str(date), count) for date, count in rows] == [("2026-03-01", 1), ("2026-03-02", 2)]

"""The PostgreSQL L2 effect lane serializes connections and never overtakes the oldest job."""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from core.foundation.db.models import MemoryOutbox
from core.memory.outbox import effect_lane as E


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgresql_effect_lane_serializes_connections_and_checks_oldest(monkeypatch):
    database_url = os.getenv("TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("TEST_POSTGRES_URL is required for the PostgreSQL lane profile")

    admin_engine = create_engine(database_url)
    schema = f"harness69_lane_{uuid.uuid4().hex[:12]}"
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))

    lane_engine = create_engine(
        database_url,
        connect_args={"options": f"-csearch_path={schema}"},
        pool_size=4,
        max_overflow=0,
    )
    MemoryOutbox.__table__.create(lane_engine)
    factory = sessionmaker(bind=lane_engine)
    monkeypatch.setattr(E, "SessionLocal", factory)
    scope_key = "postgres-lane-scope"

    def processing_job(key):
        return MemoryOutbox(
            id=f"job-{key}",
            message_id=f"m-{key}",
            scope_key=scope_key,
            job_kind="candidate",
            layer="L2:procedural",
            candidate_hash=f"hash-{key}",
            payload_json={},
            status="processing",
            lease_owner=f"worker-{key}",
        )

    try:
        with factory() as db:
            db.add(processing_job("a"))
            db.commit()

        entered: list[str] = []
        first_entered = asyncio.Event()
        release_first = asyncio.Event()

        async def hold_lane(label: str):
            async with E.ordered_l2_effect(scope_key, "job-a"):
                entered.append(label)
                if label == "first":
                    first_entered.set()
                    await release_first.wait()

        first = asyncio.create_task(hold_lane("first"))
        await asyncio.wait_for(first_entered.wait(), timeout=2)
        second = asyncio.create_task(hold_lane("second"))
        await asyncio.sleep(0.15)
        assert entered == ["first"]
        release_first.set()
        await asyncio.wait_for(asyncio.gather(first, second), timeout=3)
        assert entered == ["first", "second"]

        with factory() as db:
            db.add(processing_job("b"))
            db.commit()

        with pytest.raises(E.EffectLaneDeferred):
            async with E.ordered_l2_effect(scope_key, "job-b"):
                pytest.fail("a later PostgreSQL effect must not overtake the oldest row")
    finally:
        lane_engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin_engine.dispose()

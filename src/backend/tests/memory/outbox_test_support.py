from types import SimpleNamespace

from sqlalchemy.orm import sessionmaker

from core.foundation.db.models import ChatMessage, ChatSession, MemoryOutbox
from core.memory.vector import client as memory_backend
from core.memory.outbox import effect_lane as E
from core.memory import outbox as O
from core.memory.profile import store as PS
from core.memory.context import MemoryContext
from core.foundation.infra.time import utc_now
from core.memory.writing import writers as W
from core.memory.writing.router import ExtractorType
from core.memory.outbox import common as outbox_common
from core.memory.outbox import enqueue as outbox_enqueue
from core.memory.outbox import jobs as outbox_jobs
from core.memory.outbox import leases as outbox_leases
from core.memory.outbox import settlement as outbox_settlement
from tests.db_support import share_factory


def _configure_db(db_session, monkeypatch):
    factory = sessionmaker(bind=db_session.get_bind())
    with factory() as db:
        if db.get(ChatSession, "c1") is None:
            db.add(ChatSession(chat_id="c1", user_id="u1", title="memory outbox test"))
            db.commit()
    monkeypatch.setattr(outbox_common, "SessionLocal", factory)
    monkeypatch.setattr(E, "SessionLocal", factory)
    monkeypatch.setattr(PS, "SessionLocal", factory)
    share_factory(monkeypatch, factory)
    return factory


def _memory_settings(**overrides):
    values = {
        "layered_enabled": True,
        "enabled": True,
        "bg_max_concurrency": 2,
        "outbox_lease_s": 30,
        "outbox_poll_interval_s": 1,
        "outbox_max_attempts": 3,
        "outbox_retry_base_s": 0,
        "llm_gate_enabled": True,
        "gate_timeout_s": 1,
        "extract_timeout_s": 1,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _add_assistant_message(factory, message_id: str, *, extra_data=None) -> None:
    with factory() as db:
        db.add(ChatMessage(message_id=message_id, chat_id="c1", role="assistant", content="ok", extra_data=extra_data))
        db.commit()


def close_milvus_breaker(monkeypatch) -> None:
    monkeypatch.setattr(
        W,
        "milvus_breaker",
        SimpleNamespace(is_open=lambda: False, record_success=lambda: None, record_failure=lambda: None),
    )


def stub_memory_get(monkeypatch, *, user_id: str = "u1", workspace_id: str = "default") -> None:
    monkeypatch.setattr(
        memory_backend,
        "get_memory",
        lambda: SimpleNamespace(get=lambda ident: {"id": ident, "user_id": user_id, "metadata": {"workspace_id": workspace_id}}),
    )


def enqueue_candidate_job(parent_id: str, ctx: MemoryContext, extractor: ExtractorType, data: dict) -> str:
    """A candidate row as a finished pipeline leaves it, without running the pipeline."""
    body = {"extractor": extractor.value, "data": data}
    job_id = outbox_enqueue._admit(
        ctx,
        job_kind="candidate",
        layer=outbox_jobs._LAYER_BY_EXTRACTOR[extractor],
        identity=body,
        body=body,
    )
    with outbox_common.SessionLocal() as db:
        db.get(MemoryOutbox, job_id).parent_id = parent_id
        db.commit()
    return job_id


def claim_and_detach(factory, job_id: str, owner: str) -> MemoryOutbox:
    assert outbox_leases.claim_specific(job_id, owner) is True
    with factory() as db:
        row = db.get(MemoryOutbox, job_id)
        db.expunge(row)
        return row


def enqueue_processing_settlement(
    factory, message_id: str, lease_owner: str, *, attempts: int = 1, extra_data=None
) -> str:
    ctx = MemoryContext(user_id="u1", message_id=message_id, write_enabled=True)
    pipeline_id = O.enqueue_pipeline_job(ctx, "remember", "ok")
    with factory() as db:
        db.get(MemoryOutbox, pipeline_id).status = "succeeded"
        settlement_id = outbox_settlement.enqueue_settlement_if_ready(db, message_id, utc_now())
        settlement = db.get(MemoryOutbox, settlement_id)
        settlement.status = "processing"
        settlement.lease_owner = lease_owner
        settlement.attempts = attempts
        if extra_data is not None:
            db.add(ChatMessage(message_id=message_id, chat_id="c1", role="assistant", content="ok", extra_data=extra_data))
        db.commit()
    return settlement_id

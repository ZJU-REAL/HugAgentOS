"""Embedding facts: native width and ``dimensions`` support, settled once and only read at runtime.

There is no default width: a probe that cannot conclude writes nothing, and a
runtime caller without settled facts either probes once (and persists) or fails
with a clear message.
"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from core.models.probing.target import ProbeTarget
from core.models.retrieval import embedding_facts as facts_mod
from core.models import repository as model_repository
from core.models.retrieval.embedding_facts import EmbeddingFacts, EmbeddingSpec
from tests.db_support import share_factory

URL = "http://embed.test/v1"


class _Endpoint:
    """Fake /embeddings: ``native`` wide; ``dimensions`` honoured, ignored, rejected or failing."""

    native, dimensions, first_status = 8, "honour", 200

    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, base_url, api_key, model_name, extra_body, timeout):
        self.calls.append(dict(extra_body))
        status, width = self.first_status, self.native
        if asked := extra_body.get("dimensions"):
            status = {"reject": 400, "fail": 503}.get(self.dimensions, 200)
            width = asked if self.dimensions == "honour" else self.native
        if isinstance(status, Exception):
            raise status
        body = {"data": [{"index": 0, "embedding": [0.1] * width}]}
        return SimpleNamespace(status_code=status, ok=status < 300, json=lambda: body)


@pytest.fixture
def endpoint(monkeypatch):
    fake = _Endpoint()
    monkeypatch.setattr(facts_mod, "_post", fake)
    state = facts_mod.process_state()
    monkeypatch.setattr(state, "facts", {})
    monkeypatch.setattr(state, "failed_at", {})
    return fake


# ── probe ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "behaviour, target, accepts",
    # No target configured: support is tested with a width that differs from native.
    [("honour", None, True), ("honour", 256, True), ("ignore", None, False), ("reject", None, False)],
)
def test_probe_measures_native_width_and_dimensions_support(endpoint, behaviour, target, accepts):
    endpoint.native = 4096
    endpoint.dimensions = behaviour

    facts = facts_mod.probe_embedding_facts(URL, "k", "m", target)

    assert facts == EmbeddingFacts(native_dim=4096, accepts_dimensions=accepts)
    assert endpoint.calls == [{}, {"dimensions": target or 2048}]


@pytest.mark.parametrize(
    "first, dimensions", [(401, "honour"), (ConnectionError("down"), "honour"), (200, "fail")]
)
@pytest.mark.asyncio
async def test_an_inconclusive_probe_writes_nothing(rows, endpoint, first, dimensions):
    endpoint.first_status, endpoint.dimensions = first, dimensions
    extra = {"temperature": 0}
    rows["rows"] = [_row("e1")]

    await facts_mod.autofill_embedding_facts(ProbeTarget("openai_compatible", URL, "k", "m", "embedding", extra))

    assert extra == {"temperature": 0}
    assert await facts_mod.backfill_missing_embedding_facts() == 0
    assert rows["writes"] == []


@pytest.mark.asyncio
async def test_saving_a_chat_model_probes_nothing(endpoint):
    await facts_mod.autofill_embedding_facts(ProbeTarget("openai_compatible", URL, "k", "m", "chat", extra := {}))
    assert extra == {} and endpoint.calls == []


# ── pure rules ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "facts, target, spec",
    [
        (EmbeddingFacts(4096, True), None, EmbeddingSpec(4096)),
        (EmbeddingFacts(4096, True), 1024, EmbeddingSpec(1024, 1024)),
        (EmbeddingFacts(4096, True), 4096, EmbeddingSpec(4096)),
        # qwen3-style: target configured but the endpoint rejects ``dimensions``.
        (EmbeddingFacts(4096, False), 1024, EmbeddingSpec(4096)),
    ],
)
def test_dimensions_are_sent_only_when_configured_and_supported(facts, target, spec):
    assert facts_mod.spec_for(facts, target) == spec


def test_facts_go_stale_when_endpoint_model_or_target_changes():
    extra = {"dimensions": 512}
    facts_mod.record_facts(extra, URL + "/", "m", EmbeddingFacts(1024, True))

    assert facts_mod.stored_facts(extra, URL, "m") == EmbeddingFacts(1024, True)
    assert facts_mod.stored_facts(extra, URL, "other") is None
    assert facts_mod.stored_facts(extra, "http://elsewhere/v1", "m") is None
    assert facts_mod.stored_facts({**extra, "dimensions": 256}, URL, "m") is None


# ── startup backfill ─────────────────────────────────────────────────


def _row(pid, **kw):
    defaults = {"provider_type": "embedding", "is_active": True, "model_name": f"model-{pid}"}
    return SimpleNamespace(
        **{"provider_id": pid, "base_url": URL, "api_key": "k", "extra_config": {}, **defaults, **kw}
    )


@pytest.fixture
def rows(monkeypatch, endpoint):
    state = {"rows": [], "writes": []}

    def _get(db, pid):
        return next((row for row in state["rows"] if row.provider_id == pid), None)

    def _update(db, pid, extra_config):
        state["writes"].append((pid, extra_config))
        _get(db, pid).extra_config = extra_config

    share_factory(monkeypatch, nullcontext)
    monkeypatch.setattr(model_repository, "list_providers", lambda db: state["rows"])
    monkeypatch.setattr(model_repository, "get_provider", _get)
    monkeypatch.setattr(model_repository, "update_provider", _update)
    return state


@pytest.mark.asyncio
async def test_backfill_settles_old_rows_once(rows, endpoint):
    rows["rows"] = [
        _row("e1", extra_config={"dimensions": 4, "timeout": 30}),
        _row("c1", provider_type="chat"),
        _row("off", is_active=False),
    ]

    assert await facts_mod.backfill_missing_embedding_facts() == 1
    ((pid, extra),) = rows["writes"]
    assert (pid, extra["timeout"]) == ("e1", 30)
    assert facts_mod.stored_spec(extra, URL, "model-e1") == EmbeddingSpec(4, 4)

    endpoint.calls.clear()
    assert await facts_mod.backfill_missing_embedding_facts() == 0
    assert endpoint.calls == []


@pytest.mark.asyncio
async def test_backfill_does_not_record_facts_for_a_row_edited_meanwhile(rows, endpoint, monkeypatch):
    rows["rows"] = [_row("e1")]
    real = facts_mod.probe_embedding_facts

    def _probe_then_edit(*args):
        rows["rows"][0].model_name = "renamed"
        return real(*args)

    monkeypatch.setattr(facts_mod, "probe_embedding_facts", _probe_then_edit)

    assert await facts_mod.backfill_missing_embedding_facts() == 0
    assert rows["writes"] == []


# ── runtime ──────────────────────────────────────────────────────────


def _resolved(monkeypatch, extra, provider_id="e1"):
    monkeypatch.setattr(facts_mod, "_resolve", lambda: (URL, "m", "k", extra, provider_id))


def test_settled_facts_are_read_without_any_request(monkeypatch, endpoint):
    extra = {"dimensions": 4}
    facts_mod.record_facts(extra, URL, "m", EmbeddingFacts(8, True))
    _resolved(monkeypatch, extra)

    active = facts_mod.active_embedding()

    assert active.spec == EmbeddingSpec(4, 4)
    assert facts_mod.embedding_request_extra(active.spec) == {"dimensions": 4}
    assert endpoint.calls == []


def test_unsettled_row_is_probed_once_and_persisted(monkeypatch, rows, endpoint):
    rows["rows"] = [_row("e1", model_name="m")]
    _resolved(monkeypatch, {})

    assert facts_mod.active_embedding().spec == EmbeddingSpec(8)
    assert facts_mod.active_embedding().spec == EmbeddingSpec(8)

    assert len(endpoint.calls) == 2  # one probe pair, then the process cache
    assert facts_mod.stored_spec(rows["rows"][0].extra_config, URL, "m") == EmbeddingSpec(8)


def test_unreachable_unsettled_endpoint_fails_loudly_without_hammering(monkeypatch, endpoint):
    endpoint.first_status = ConnectionError("down")
    _resolved(monkeypatch, {}, provider_id="")

    for _ in range(3):
        with pytest.raises(facts_mod.EmbeddingFactsUnavailable, match="尚未探明"):
            facts_mod.active_embedding()

    assert len(endpoint.calls) == 1


# ── consumers ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "spec, sent_dimensions",
    [(EmbeddingSpec(1024, 1024), 1024), (EmbeddingSpec(4096), None)],  # None: endpoint rejects it
)
def test_memory_collection_and_requests_follow_the_settled_facts(monkeypatch, spec, sent_dimensions):
    from core.memory.vector import client as backend

    active = facts_mod.ActiveEmbedding(URL, "m", "k", spec)
    monkeypatch.setattr(facts_mod, "active_embedding", lambda: active)

    cfg = backend._build_mem0_config()

    assert cfg["embedder"]["config"]["embedding_dims"] == sent_dimensions
    assert cfg["vector_store"]["config"]["embedding_model_dims"] == spec.dim


def test_mcp_overlay_carries_only_a_settled_width(monkeypatch):
    from core.models.config import ModelConfigService, ResolvedModelConfig
    from core.models.mcp_env import mcp_env_overlay

    settled = {"dimensions": 1024}
    facts_mod.record_facts(settled, URL, "m", EmbeddingFacts(4096, False))
    for extra, expected in ((settled, "4096"), ({"dimensions": 1024}, None)):
        cfg = ResolvedModelConfig(base_url=URL, api_key="k", model_name="m", extra=extra)
        monkeypatch.setattr(
            ModelConfigService, "resolve", lambda self, role: cfg if role == "embedding" else None
        )
        assert mcp_env_overlay().get("MEM0_EMBED_DIMS") == expected


# ── admin save / test routes ─────────────────────────────────────────


@pytest.fixture
def model_api(db_session, monkeypatch, endpoint):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    from api.deps import require_system_settings
    from api.routes.v1 import models as routes
    from core.foundation.db.engine import get_db
    from core.models import config as model_config
    from core.models.config import ModelConfigService
    from tests.db_support import share_session

    async def _connected(*_a, **_kw):
        return {"success": True, "latency_ms": 1, "error": None}

    monkeypatch.setattr(routes, "check_connection", _connected)
    monkeypatch.setattr(ModelConfigService, "_instance", ModelConfigService())
    monkeypatch.setattr(model_config, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[require_system_settings] = lambda: None
    app.dependency_overrides[get_db] = lambda: db_session
    share_session(monkeypatch, db_session)
    with TestClient(app) as client:
        yield client, db_session


def _extra(db, pid):
    from core.models.repository import get_provider

    db.expire_all()
    return get_provider(db, pid).extra_config


def test_saving_an_embedding_model_settles_its_facts(model_api, endpoint):
    client, db = model_api
    body = {"display_name": "e", "provider_type": "embedding", "base_url": URL + "/",
            "api_key": "k", "model_name": "m", "extra_config": {"dimensions": 4}}

    pid = client.post("/v1/models/providers", json=body).json()["data"]["provider_id"]

    assert facts_mod.stored_spec(_extra(db, pid), URL, "m") == EmbeddingSpec(4, 4)

    # Unchanged endpoint/model/target: no new probe. A model change re-probes.
    endpoint.calls.clear()
    client.put(f"/v1/models/providers/{pid}", json={"display_name": "renamed"})
    assert endpoint.calls == []
    client.put(f"/v1/models/providers/{pid}", json={"model_name": "m2"})
    assert facts_mod.stored_spec(_extra(db, pid), URL, "m2") == EmbeddingSpec(4, 4)
    assert endpoint.calls


def test_connection_test_settles_a_row_saved_while_the_endpoint_was_down(model_api, endpoint):
    from core.models.repository import create_provider

    client, db = model_api
    row = create_provider(db, display_name="e", provider_type="embedding", base_url=URL,
                          api_key="k", model_name="m", extra_config={})

    assert client.post(f"/v1/models/providers/{row.provider_id}/test").status_code == 200

    assert facts_mod.stored_spec(_extra(db, row.provider_id), URL, "m") == EmbeddingSpec(8)

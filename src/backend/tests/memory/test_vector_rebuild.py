"""Changing the embedding model never loses a memory (real embedded Milvus, fake embedding endpoint)."""

import asyncio
import threading
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from core.foundation.db.models import ContentBlock
from core.foundation.infra.time import utc_now
from core.memory.constants import MEMORY_COLLECTION_NAME
from core.memory.vector import client as backend
from core.memory.vector import expiry as ttl_sweeper
from core.memory.vector import rebuild as vector_rebuild
from sqlalchemy.orm import sessionmaker
from tests.db_support import memory_engine, share_factory

pytest.importorskip("milvus_lite")
from mem0.vector_stores.milvus import MilvusDB  # noqa: E402
from pymilvus import MilvusClient  # noqa: E402


class _Endpoint:
    """An embedding endpoint: one fixed vector per model, so a vector tells which model made it."""

    def __init__(self):
        self.calls, self.fail_after, self.on_call = 0, None, None

    def client(self, entry, **_kwargs):
        def create(*, input, model, **extra):
            self.calls += 1
            if self.on_call:
                self.on_call()
            if self.fail_after is not None and self.calls > self.fail_after:
                raise RuntimeError("embedding endpoint is down")
            width, axis = entry["test_axis"]
            vector = [float(position == axis) for position in range(width)]
            return SimpleNamespace(
                data=[SimpleNamespace(index=i, embedding=vector) for i in range(len(input))]
            )

        return SimpleNamespace(embeddings=SimpleNamespace(create=create), close=lambda: None)


@pytest.fixture
def store(tmp_path, monkeypatch):
    engine = memory_engine(tables=[ContentBlock.__table__])
    share_factory(monkeypatch, sessionmaker(bind=engine))
    endpoint = _Endpoint()
    monkeypatch.setattr("core.memory.llm.openai_client", endpoint.client)
    monkeypatch.setattr(vector_rebuild, "_NOTICE_CHANGE_S", 0)
    uri = str(tmp_path / "memories.db")

    def cfg(model, width=4, axis=0):
        return {
            "embedder": {
                "config": {"model": model, "embedding_dims": None, "test_axis": (width, axis)}
            },
            "vector_store": {
                "provider": "milvus",
                "config": {
                    "url": uri,
                    "token": "",
                    "embedding_model_dims": width,
                    "metric_type": "COSINE",
                },
            },
        }

    def write(rows, *, width=4, name=MEMORY_COLLECTION_NAME):
        db = MilvusDB(
            url=uri,
            token="",
            collection_name=name,
            embedding_model_dims=width,
            metric_type="COSINE",
            db_name="",
        )
        db.insert(list(rows), [[1.0] + [0.0] * (width - 1)] * len(rows), list(rows.values()))
        db.client.close()

    def read(name):
        client = MilvusClient(uri=uri)
        try:
            if not client.has_collection(name):
                return None
            client.load_collection(name)
            return {
                row["id"]: (row["metadata"]["data"], [round(v, 1) for v in row["vectors"]])
                for row in client.query(
                    name,
                    filter='id != ""',
                    output_fields=["id", "metadata", "vectors"],
                    limit=16000,
                )
            }
        finally:
            client.close()

    yield SimpleNamespace(cfg=cfg, write=write, read=read, endpoint=endpoint, uri=uri)
    engine.dispose()


def _memories(count, prefix="m"):
    return {
        f"{prefix}{i}": {"data": f"memory {i}", "layer": "L2", "user_id": "u"} for i in range(count)
    }


def test_first_start_keeps_the_existing_collection(store):
    store.write(_memories(3))
    assert vector_rebuild.current_collection(store.cfg("a")) == MEMORY_COLLECTION_NAME
    assert len(store.read(MEMORY_COLLECTION_NAME)) == 3


@pytest.mark.parametrize(
    "width, axis", [(6, 5), (4, 1)], ids=["other-width", "same-width-other-model"]
)
def test_every_memory_moves_to_the_new_model(store, width, axis):
    store.write(_memories(1130))
    vector_rebuild.current_collection(store.cfg("a"))
    new = store.cfg("b", width, axis)
    assert vector_rebuild.current_collection(new) is None  # Unavailable, not mixed.

    assert vector_rebuild.rebuild(new, still_wanted=lambda: True)
    name = vector_rebuild.current_collection(new)
    rows = store.read(name)
    assert len(rows) == 1130 and rows["m7"] == (
        "memory 7",
        [float(i == axis) for i in range(width)],
    )
    assert (
        len(store.read(MEMORY_COLLECTION_NAME)) == 1130
    )  # Kept until the switch has proved itself.


@pytest.mark.parametrize("failure", ["embedding", "insert", "count", "changed-again"])
def test_a_failed_move_keeps_the_stored_memories_and_can_be_repeated(store, monkeypatch, failure):
    store.write(_memories(250))
    vector_rebuild.current_collection(store.cfg("a"))
    new = store.cfg("b", 6, 5)
    with monkeypatch.context() as broken:
        if failure == "embedding":
            store.endpoint.fail_after = 8
        elif failure == "insert":
            broken.setattr(
                MilvusDB, "insert", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("too large"))
            )
        elif failure == "count":
            broken.setattr(vector_rebuild, "_count", lambda *a: 249)
        with pytest.raises(RuntimeError):
            vector_rebuild.rebuild(new, still_wanted=lambda: failure != "changed-again")
    assert len(store.read(MEMORY_COLLECTION_NAME)) == 250
    assert vector_rebuild.current_collection(store.cfg("a")) == MEMORY_COLLECTION_NAME

    store.endpoint.fail_after = None
    assert vector_rebuild.rebuild(new, still_wanted=lambda: True)
    assert len(store.read(vector_rebuild.current_collection(new))) == 250


def test_writes_of_a_process_still_on_the_old_model_are_carried_over(store):
    store.write(_memories(20))
    vector_rebuild.current_collection(store.cfg("a"))

    def old_process():
        store.endpoint.on_call = None
        client = MilvusClient(uri=store.uri)  # Shares the rebuild's connection, so it stays open.
        late = {
            "id": "late",
            "vectors": [1.0, 0, 0, 0],
            "metadata": {"data": "written meanwhile"},
            "text": "x",
        }
        client.insert(MEMORY_COLLECTION_NAME, [late])
        client.delete(MEMORY_COLLECTION_NAME, ids=["m3"])

    store.endpoint.on_call = old_process
    new = store.cfg("b", 6, 5)
    assert vector_rebuild.rebuild(new, still_wanted=lambda: True)
    rows = store.read(vector_rebuild.current_collection(new))
    assert "late" in rows and "m3" not in rows and len(rows) == 20


def test_going_back_to_the_first_model_uses_the_current_memories(store):
    store.write(_memories(3))
    first, second = store.cfg("a"), store.cfg("b", 6, 5)
    vector_rebuild.current_collection(first)
    vector_rebuild.rebuild(second, still_wanted=lambda: True)
    store.write(_memories(2, "new"), width=6, name=vector_rebuild.current_collection(second))
    assert vector_rebuild.current_collection(first) is None
    vector_rebuild.rebuild(first, still_wanted=lambda: True)
    assert len(store.read(vector_rebuild.current_collection(first))) == 5
    assert store.read(MEMORY_COLLECTION_NAME) is None  # Two switches ago.


def test_the_replaced_collection_goes_after_a_day(store):
    store.write(_memories(3))
    vector_rebuild.current_collection(store.cfg("a"))
    vector_rebuild.rebuild(store.cfg("b", 6, 5), still_wanted=lambda: True)
    client = MilvusClient(uri=store.uri)
    try:
        assert vector_rebuild.drop_replaced_collection(client) is None
        pointer = vector_rebuild._read_pointer()
        vector_rebuild._write_pointer(
            {**pointer, "switched_at": (utc_now() - timedelta(days=2)).isoformat()}
        )
        assert vector_rebuild.drop_replaced_collection(client) == MEMORY_COLLECTION_NAME
        assert not client.has_collection(MEMORY_COLLECTION_NAME) and client.has_collection(
            pointer["collection"]
        )
        assert vector_rebuild.drop_replaced_collection(client) is None
    finally:
        client.close()


# ── The shared instance ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def instances(monkeypatch):
    """``backend`` with the store and mem0 replaced: only its caching and hand-over run."""
    current = {"model": "a", "version": 1, "collection": {"a": "col-a"}, "built": []}
    monkeypatch.setattr(
        backend,
        "settings",
        SimpleNamespace(memory=SimpleNamespace(enabled=True, graph_enabled=False)),
    )
    monkeypatch.setattr(backend, "_desktop_memory_epoch", lambda: "")
    monkeypatch.setattr(backend, "_config_version", lambda: current["version"])
    monkeypatch.setattr(backend, "_STATE", backend.BackendState())

    def config():
        entry = {"config": {"api_key": "k", "model": current["model"]}}
        return {
            "llm": entry,
            "embedder": entry,
            "vector_store": {"provider": "milvus", "config": {}},
        }

    def build(cfg):
        instance = SimpleNamespace(
            collection=cfg["vector_store"]["config"]["collection_name"],
            vector_store=SimpleNamespace(client=SimpleNamespace(load_collection=lambda **kw: None)),
            llm=None,
            embedding_model=None,
        )
        current["built"].append(instance)
        return instance

    monkeypatch.setattr(backend, "_build_mem0_config", config)
    monkeypatch.setattr(
        vector_rebuild,
        "current_collection",
        lambda cfg: current["collection"].get(current["model"]),
    )
    monkeypatch.setitem(
        __import__("sys").modules,
        "mem0",
        SimpleNamespace(Memory=SimpleNamespace(from_config=build)),
    )
    return current


def test_another_process_changing_the_model_replaces_this_ones_client(instances):
    first = backend.get_memory()
    instances["version"] = 2  # An unrelated model was edited.
    assert backend.get_memory() is first and len(instances["built"]) == 1
    instances.update(version=3, model="b", collection={"b": "col-b"})
    assert backend.get_memory().collection == "col-b"


def test_callers_do_not_wait_while_the_memories_are_embedded_again(instances, monkeypatch):
    started, finish = threading.Event(), threading.Event()

    def rebuild(cfg, *, still_wanted):
        started.set()
        assert finish.wait(5) and still_wanted()
        instances["collection"]["b"] = "col-b"
        return True

    monkeypatch.setattr(vector_rebuild, "rebuild", rebuild)
    backend.get_memory()
    instances.update(version=2, model="b")
    began = time.monotonic()
    assert backend.get_memory() is None and started.wait(5)
    assert backend.get_memory() is None and backend.vectors_unavailable()
    assert time.monotonic() - began < 2
    finish.set()
    deadline = time.monotonic() + 5
    while backend.vectors_unavailable() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert backend.get_memory().collection == "col-b"


def test_a_failed_attempt_is_repeated_later_not_at_once(instances, monkeypatch):
    attempts = []

    def rebuild(cfg, *, still_wanted):
        attempts.append(1)
        raise RuntimeError("down")

    monkeypatch.setattr(vector_rebuild, "rebuild", rebuild)
    instances.update(model="b")
    assert backend.get_memory() is None
    deadline = time.monotonic() + 5
    while backend.process_state().rebuild_retry_at == float("inf") and time.monotonic() < deadline:
        time.sleep(0.01)
    assert backend.get_memory() is None and attempts == [1]


# ── The nightly sweep ───────────────────────────────────────────────────────────────────────


def test_the_sweep_reaches_expired_memories_behind_any_number_of_valid_ones(store, monkeypatch):
    later, past = (date.today() + timedelta(days=90)).isoformat(), "2020-01-01"
    rows = _memories(1200)
    for payload in rows.values():
        payload["expiration_date"] = later
    rows["zz-expired"] = {"data": "old", "layer": "L2", "expiration_date": past}
    rows["zz-legacy"] = {
        "data": "old",
        "layer": "L2",
        "ttl_days": 1,
        "created_at": "2020-01-01T00:00:00",
    }
    store.write(rows)
    client = MilvusClient(uri=store.uri)
    client.load_collection(MEMORY_COLLECTION_NAME)
    deleted = []
    memory = SimpleNamespace(
        vector_store=SimpleNamespace(client=client, collection_name=MEMORY_COLLECTION_NAME),
        delete=deleted.append,
    )
    monkeypatch.setattr(
        ttl_sweeper, "settings", SimpleNamespace(memory=SimpleNamespace(enabled=True))
    )
    monkeypatch.setattr(backend, "get_memory", lambda: memory)
    try:
        stats = asyncio.run(ttl_sweeper.sweep_expired_memories(scan_limit=5))
    finally:
        client.close()
    assert sorted(deleted) == ["zz-expired", "zz-legacy"] and stats["scanned"] == 1202

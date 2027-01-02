"""Durable physical-attempt and append-only event coverage."""

from __future__ import annotations

from types import SimpleNamespace

import core.chat.suggestions.followups as chat_followups
import pytest
from core.foundation.harness.events import Event, EventSink
from core.foundation.harness.usage import AttemptUsage, MemoryUsageRecorder, UsageAttempt
from core.foundation.observability.ledger import DurableEventStore, HarnessUsageLedger
from core.models.usage import instrument_model_usage, model_usage_scope
from core.runs.journal.run_journal import RunJournal
from tests.db_support import file_engine, session_factory


def _accept_run(sessions, run_id: str = "run-ledger", message_id: str | None = None) -> None:
    RunJournal(sessions).accept(
        run_id=run_id,
        message_id=message_id or f"msg-{run_id}",
        chat_id="chat-ledger",
        user_id="user-ledger",
        request_payload={"kind": "chat"},
        recovery_snapshot={"kind": "chat", "worker_args": {}},
    )


def _fake_http_client(responses: list):
    class Response:
        def __init__(self, status_code: int, payload=None, text: str = ""):
            self.status_code = status_code
            self._payload = payload or {}
            self.text = text

        def json(self):
            return self._payload

    queue = [r if hasattr(r, "json") else Response(*r) for r in responses]

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return queue.pop(0)

    return Client


def _make_attempt(
    run_id: str = "run-ledger",
    *,
    kind: str = "model",
    op: str = "provider-model",
    provider: str | None = None,
    model: str | None = None,
    status: str = "success",
    latency_ms: int = 1,
    usage: AttemptUsage | None = None,
    **extra,
) -> UsageAttempt:
    return UsageAttempt(
        run_id=run_id,
        kind=kind,
        operation_name=op,
        provider=provider,
        model=model,
        status=status,
        latency_ms=latency_ms,
        usage=usage or AttemptUsage(),
        **extra,
    )


@pytest.fixture()
def ledger_env(tmp_path):
    engine = file_engine(tmp_path / "harness-ledger.sqlite")
    sessions = session_factory(engine)
    _accept_run(sessions, "run-ledger", "msg-ledger")
    yield sessions
    engine.dispose()


def test_attempt_rows_are_append_only_and_aggregate_is_derived(ledger_env):
    ledger = HarnessUsageLedger(ledger_env)
    first = ledger.record_attempt(
        _make_attempt(
            provider="provider",
            model="provider-model",
            status="failed",
            latency_ms=20,
            usage=AttemptUsage(prompt_tokens=5),
        )
    )
    second = ledger.record_attempt(
        _make_attempt(
            provider="provider",
            model="provider-model",
            latency_ms=30,
            retry_of=first.attempt_seq,
            usage=AttemptUsage(
                prompt_tokens=10, completion_tokens=4, cache_read_tokens=3, cache_write_tokens=2
            ),
        )
    )
    ledger.record_attempt(_make_attempt(kind="tool", op="write", effect_id="eff-1", latency_ms=9))

    assert first.attempt_seq == 1 and first.retry_of is None
    assert second.attempt_seq == 2 and second.retry_of == 1
    rows = ledger.attempts("run-ledger")
    assert [row.attempt_seq for row in rows] == [1, 2, 3]
    assert rows[2].effect_id == "eff-1"
    assert ledger.aggregate("run-ledger") == {
        "attempt_count": 3,
        "failed_attempts": 1,
        "by_kind": {"model": 2, "tool": 1, "hook": 0},
        "prompt_tokens": 15,
        "completion_tokens": 4,
        "cache_read_tokens": 3,
        "cache_write_tokens": 2,
        "total_tokens": 19,
        "latency_ms": 59,
    }


def test_a_retry_in_the_same_batch_links_to_the_failed_attempt(ledger_env):
    ledger = HarnessUsageLedger(ledger_env)
    failed, retried = ledger.record_attempts(
        [
            _make_attempt(kind="tool", op="write", effect_id="eff-1", status="failed"),
            _make_attempt(kind="tool", op="write", effect_id="eff-1"),
        ]
    )
    assert (failed.attempt_seq, failed.retry_of) == (1, None)
    assert (retried.attempt_seq, retried.retry_of) == (2, 1)


@pytest.mark.asyncio
async def test_model_retry_wrapper_records_each_physical_call(ledger_env):
    ledger = HarnessUsageLedger(ledger_env)

    class FakeModel:
        model = "retry-model"
        max_retries = 1

        def __init__(self):
            self.calls = 0

        async def _call_api(self, model_name, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("provider unavailable")
            return SimpleNamespace(
                usage=SimpleNamespace(
                    input_tokens=21,
                    output_tokens=8,
                    cache_input_tokens=5,
                    cache_creation_input_tokens=2,
                )
            )

        async def __call__(self):
            last = None
            for _ in range(self.max_retries + 1):
                try:
                    return await self._call_api(self.model)
                except Exception as exc:  # noqa: BLE001
                    last = exc
            raise last

    model = FakeModel()
    instrument_model_usage(model, provider="fake-provider")
    with model_usage_scope("run-ledger", ledger):
        await model()

    rows = [row for row in ledger.attempts("run-ledger") if row.kind == "model"]
    assert [row.status for row in rows] == ["failed", "success"]
    assert rows[1].retry_of == rows[0].attempt_seq
    assert rows[1].provider == "fake-provider"
    assert rows[1].usage == AttemptUsage(21, 8, 5, 2)
    assert ledger.aggregate("run-ledger")["total_tokens"] == 29

    _accept_run(ledger_env, "run-ledger-2", "msg-ledger-2")
    # Re-instrumenting a cached model must not stack wrappers or leak the previous run binding.
    instrument_model_usage(model, provider="fake-provider")
    with model_usage_scope("run-ledger-2", ledger):
        await model()
    assert len(ledger.attempts("run-ledger")) == 2
    second_run = ledger.attempts("run-ledger-2")
    assert len(second_run) == 1 and second_run[0].retry_of is None

    _accept_run(ledger_env, "run-ledger-3", "msg-ledger-3")

    class StructuredModel:
        model = "structured-model"
        max_retries = 0

        async def _call_api(self, model_name, **kwargs):
            return SimpleNamespace(usage=SimpleNamespace(input_tokens=7, output_tokens=3))

        async def _call_api_with_structured_output(self, model_name, **kwargs):
            return await self._call_api(model_name, **kwargs)

    structured = instrument_model_usage(StructuredModel())
    with model_usage_scope("run-ledger-3", ledger):
        await structured._call_api_with_structured_output(structured.model)
    structured_rows = ledger.attempts("run-ledger-3")
    assert len(structured_rows) == 1
    assert structured_rows[0].usage == AttemptUsage(7, 3)


@pytest.mark.asyncio
async def test_durable_event_store_allocates_sequence_before_observers(ledger_env):
    sink = EventSink(DurableEventStore(ledger_env))
    seen = []
    sink.subscribe(lambda event: seen.append((event.event_seq, event.payload["value"])))
    one = await sink.append(
        Event.create(
            run_id="run-ledger", event_type="one", phase="before_run", payload={"value": 1}
        )
    )
    two = await sink.append(
        Event.create(
            run_id="run-ledger", event_type="two", phase="before_model", payload={"value": 2}
        )
    )
    assert (one.event_seq, two.event_seq) == (1, 2)
    assert seen == [(1, 1), (2, 2)]


@pytest.mark.asyncio
async def test_compaction_http_retry_is_also_physical_model_usage(ledger_env, monkeypatch):
    import core.chat.compaction.summary as compaction
    from core.models.completions.endpoint import Endpoint

    ledger = HarnessUsageLedger(ledger_env)
    monkeypatch.setattr(
        compaction,
        "_resolve_summarizer_model",
        lambda: Endpoint(
            base_url="http://fake",
            api_key="key",
            model_name="summary-model",
            provider="summary-provider",
            api_protocol="chat_completions",
        ),
    )
    monkeypatch.setattr(compaction, "load_base_system_prompt", lambda: "")
    monkeypatch.setattr(
        compaction.httpx,
        "AsyncClient",
        _fake_http_client(
            [
                (400, None, "maximum context length exceeded"),
                (
                    200,
                    {
                        "choices": [{"message": {"content": "摘要"}}],
                        "usage": {"prompt_tokens": 30, "completion_tokens": 6},
                    },
                    "",
                ),
            ]
        ),
    )
    history = [{"role": "user", "content": f"old-{index}"} for index in range(10)]
    with model_usage_scope("run-ledger", ledger):
        assert await compaction.summarize(history, timeout=1) == "摘要"

    attempts = ledger.attempts("run-ledger")
    assert [row.status for row in attempts] == ["failed", "success"]
    assert attempts[1].retry_of == attempts[0].attempt_seq
    assert {row.provider for row in attempts} == {"summary-provider"}
    assert attempts[1].usage == AttemptUsage(prompt_tokens=30, completion_tokens=6)


@pytest.mark.asyncio
async def test_followup_http_call_is_included_in_run_usage(ledger_env, monkeypatch):
    from core.models import http_clients
    from core.models.completions import single_turn

    endpoint = single_turn.Endpoint(
        base_url="http://fake",
        api_key="key",
        model_name="followup-model",
        provider="followup-provider",
        api_protocol="chat_completions",
    )
    monkeypatch.setattr(chat_followups, "resolve_followup_endpoint", lambda: endpoint)
    monkeypatch.setattr(
        http_clients,
        "pooled_client",
        _fake_http_client(
            [
                (
                    200,
                    {
                        "choices": [{"message": {"content": '["下一步是什么？"]'}}],
                        "usage": {"prompt_tokens": 8, "completion_tokens": 3},
                    },
                    "",
                ),
            ]
        ),
    )
    generator = chat_followups.FollowUpGenerator()
    generator.enabled = True
    questions = await generator.generate(
        "请解释实现",
        "这是一段足够长的回答，用来确保追问生成器不会因为回答太短而跳过真实模型调用。" * 2,
        run_id="run-ledger",
        usage_recorder=HarnessUsageLedger(ledger_env),
    )
    assert questions == ["下一步是什么？"]
    rows = HarnessUsageLedger(ledger_env).attempts("run-ledger")
    assert len(rows) == 1
    assert rows[0].metadata["source"] == "followup"
    assert rows[0].provider == "followup-provider"
    assert rows[0].usage == AttemptUsage(8, 3)


@pytest.mark.asyncio
async def test_vision_fallback_records_each_physical_model_attempt(monkeypatch):
    from core.models.config import ResolvedModelConfig
    from core.models.vision.provider import VisionCallResult, VisionProvider

    provider = VisionProvider(
        ResolvedModelConfig(
            base_url="http://vision.invalid/v1",
            api_key="key",
            model_name="vision-model",
            max_tokens=100,
            timeout=5,
            provider="openai_compatible",
        )
    )
    calls = 0

    async def fake_call(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TimeoutError("first mode timed out")
        return VisionCallResult(
            text="{}",
            mode="json_object",
            usage={
                "prompt_tokens": 13,
                "completion_tokens": 2,
                "prompt_tokens_details": {"cached_tokens": 4},
            },
        )

    monkeypatch.setattr(provider, "_call", fake_call)
    recorder = MemoryUsageRecorder()
    with model_usage_scope("run-vision", recorder):
        result = await provider.describe(b"image", "image/png", "describe")

    assert result.ok
    rows = recorder.attempts("run-vision")
    assert [row.status for row in rows] == ["timeout", "success"]
    assert rows[1].retry_of == rows[0].attempt_seq
    assert rows[1].provider == "openai_compatible"
    assert rows[1].model == "vision-model"
    assert rows[1].usage == AttemptUsage(13, 2, 4, 0)


@pytest.mark.asyncio
async def test_stream_usage_aggregates_ledger_but_keeps_primary_context(monkeypatch):
    import core.foundation.observability.ledger as ledger_module
    from core.agent.loop.streaming.streaming_agent import StreamingAgent

    rows = (
        _make_attempt(
            "run-stream",
            op="vision-model",
            provider="vision",
            model="vision-model",
            usage=AttemptUsage(4, 1),
            metadata={"source": "vision"},
            attempt_seq=1,
        ),
        _make_attempt(
            "run-stream",
            op="main-model",
            provider="main",
            model="main-model",
            usage=AttemptUsage(20, 5),
            attempt_seq=2,
        ),
        _make_attempt(
            "run-stream",
            op="followup-model",
            provider="followup",
            model="followup-model",
            usage=AttemptUsage(3, 2),
            metadata={"source": "followup"},
            attempt_seq=3,
        ),
    )

    class Ledger:
        def attempts(self, run_id):
            assert run_id == "run-stream"
            return rows

    monkeypatch.setattr(ledger_module, "HarnessUsageLedger", Ledger)
    streaming = StreamingAgent(
        SimpleNamespace(state=SimpleNamespace(run_id="run-stream")), mcp_clients=[]
    )
    usage = await streaming.aget_usage()
    assert usage["total_tokens"] == 35
    assert usage["llm_call_count"] == 3
    assert usage["context_tokens"] == 25

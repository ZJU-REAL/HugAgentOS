"""Context-window auto-discovery: what each source is trusted for, and what it must refuse."""

import httpx
import pytest
from core.models.probing import context_probe
from core.models.probing.context_probe import discover_context_length
from core.models.probing.endpoint_checks import autofill_context_length
from core.models.probing.target import ProbeTarget

_VLLM_MODELS = {
    "object": "list",
    "data": [{"id": "deepseekr1", "root": "/mnt/GLM-5", "max_model_len": 131072}],
}
_GATEWAY_MODELS = {"object": "list", "data": [{"id": "qwen3.7-max"}, {"id": "deepseek-chat"}]}


def _reject_probe_handler(model_id: str, message: str):
    def _handler(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": model_id}]})
        return httpx.Response(400, json={"error": {"message": message}})

    return _handler


def _reply_on(path: str, payload: dict):
    def _handler(request):
        assert request.url.path == path
        return httpx.Response(200, json=payload)

    return _handler


def _forbid_network(msg: str):
    def _handler(request):  # pragma: no cover
        raise AssertionError(msg)

    return _handler


@pytest.mark.parametrize(
    "handler,kwargs,expected_len,expected_source,expected_confidence,note_substr",
    [
        (
            _reply_on("/v1/models", _VLLM_MODELS),
            {
                "provider": "openai_compatible",
                "base_url": "http://vllm.internal:10025/v1",
                "api_key": "sk-test",
                "model_name": "deepseekr1",
            },
            131072,
            "models_endpoint",
            "high",
            None,
        ),
        (
            _reply_on(
                "/api/show",
                {"model_info": {"general.architecture": "qwen3", "qwen3.context_length": 40960}},
            ),
            {
                "provider": "ollama",
                "base_url": "http://localhost:11434/v1",
                "api_key": "",
                "model_name": "qwen3:8b",
            },
            40960,
            "ollama_show",
            None,
            None,
        ),
        (
            lambda _r: httpx.Response(200, json=_GATEWAY_MODELS),
            {
                "provider": "openai_compatible",
                "base_url": "http://gateway.internal:8010/v1",
                "api_key": "sk-test",
                "model_name": "deepseek-chat",
            },
            64_000,
            "name_heuristic",
            "low",
            None,
        ),
        (
            lambda _r: httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {"id": "small-model", "max_model_len": 8192},
                        {"id": "big-model", "max_model_len": 1_000_000},
                    ],
                },
            ),
            {
                "provider": "openai_compatible",
                "base_url": "http://gateway.internal/v1",
                "api_key": "",
                "model_name": "some-unlisted-model",
                "allow_name_heuristic": False,
            },
            0,
            None,
            None,
            "未找到",
        ),
        (
            _reject_probe_handler(
                "qwen3-max",
                "max_tokens=99999999cannot be greater than max_model_len=max_total_tokens=262144.",
            ),
            {
                "provider": "openai_compatible",
                "base_url": "http://vllm.internal/v1",
                "api_key": "sk-test",
                "model_name": "qwen3-max",
                "allow_error_probe": True,
            },
            262144,
            "max_tokens_probe",
            "medium",
            None,
        ),
        (
            _reject_probe_handler(
                "qwen3.7-max",
                "litellm.BadRequestError: DashscopeException - <400> InternalError.Algo.InvalidParameter: Range of max_tokens should be [1, 131072].",
            ),
            {
                "provider": "openai_compatible",
                "base_url": "http://gateway.internal/v1",
                "api_key": "sk-test",
                "model_name": "qwen3.7-max",
                "allow_error_probe": True,
                "allow_name_heuristic": False,
            },
            0,
            None,
            None,
            "输出上限",
        ),
        (
            lambda _r: (_ for _ in ()).throw(httpx.ConnectError("connection refused")),
            {
                "provider": "openai_compatible",
                "base_url": "http://dead.internal/v1",
                "api_key": "",
                "model_name": "claude-3-7-sonnet",
            },
            200_000,
            "name_heuristic",
            None,
            "探测失败",
        ),
        (
            _forbid_network("no HTTP call is allowed without a base_url"),
            {
                "provider": "anthropic",
                "base_url": "",
                "api_key": "",
                "model_name": "claude-sonnet-4",
            },
            200_000,
            "name_heuristic",
            None,
            None,
        ),
    ],
    ids=[
        "vllm-max-model-len",
        "ollama-native-show",
        "gateway-name-fallback",
        "never-borrows-unrelated",
        "error-probe-vllm",
        "output-cap-rejected",
        "unreachable-degrades",
        "no-base-url-skips-network",
    ],
)
async def test_discover_context_length_scenarios(
    mock_httpx_transport,
    handler,
    kwargs,
    expected_len,
    expected_source,
    expected_confidence,
    note_substr,
):
    mock_httpx_transport(handler, target=context_probe.httpx)
    result = await discover_context_length(**kwargs)
    assert result.context_length == expected_len
    if expected_source is not None:
        assert result.source == expected_source
    if expected_confidence is not None:
        assert result.confidence == expected_confidence
    if note_substr is not None:
        assert any(note_substr in note for note in result.notes)


@pytest.mark.parametrize("reported", [-1, 12, None, "not-a-number", 999_999_999_999])
async def test_implausible_windows_are_rejected(mock_httpx_transport, reported):
    mock_httpx_transport(
        lambda _r: httpx.Response(
            200, json={"data": [{"id": "mystery-model", "max_model_len": reported}]}
        ),
        target=context_probe.httpx,
    )
    result = await discover_context_length(
        provider="openai_compatible",
        base_url="http://vllm.internal/v1",
        api_key="",
        model_name="mystery-model",
        allow_name_heuristic=False,
    )
    assert result.context_length == 0


@pytest.mark.parametrize(
    "handler,ptype,model_name,initial_extra,expected_extra",
    [
        (
            _forbid_network("a filled-in context_length must not trigger a probe"),
            "chat",
            "deepseekr1",
            {"context_length": 262144, "context_length_source": "name_heuristic"},
            {"context_length": 262144},
        ),
        (
            lambda _r: httpx.Response(200, json=_VLLM_MODELS),
            "chat",
            "deepseekr1",
            {},
            {"context_length": 131072, "context_length_source": "models_endpoint"},
        ),
        (_forbid_network("embedding providers must not be probed"), "embedding", "bge-m3", {}, {}),
    ],
    ids=["keeps-manual-value", "fills-empty-field", "skips-non-chat"],
)
async def test_save_time_autofill_behavior(
    mock_httpx_transport, handler, ptype, model_name, initial_extra, expected_extra
):
    mock_httpx_transport(handler, target=context_probe.httpx)
    extra = dict(initial_extra)
    await autofill_context_length(
        ProbeTarget("openai_compatible", "http://vllm.internal/v1", "sk", model_name, ptype, extra)
    )
    assert extra == expected_extra

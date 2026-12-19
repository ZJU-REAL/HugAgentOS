"""Context-window auto-discovery: what each source is trusted for, and what it must refuse."""
import httpx
import pytest
from api.routes.v1.models import _autofill_context_length
from core.models.providers import context_probe
from core.models.providers.context_probe import discover_context_length, from_name_heuristic

_VLLM_MODELS = {
    "object": "list",
    "data": [{"id": "deepseekr1", "object": "model", "owned_by": "vllm", "root": "/mnt/zju2/GLM-5-w4a8", "max_model_len": 131072, "permission": [{"id": "modelperm-8cd1e3a3b568dc59"}]}],
}
_GATEWAY_MODELS = {
    "object": "list",
    "data": [
        {"id": "claude-3-5-haiku-20241022", "object": "model", "owned_by": "anthropic"},
        {"id": "qwen3.7-max", "object": "model", "owned_by": "openai"},
        {"id": "deepseek-chat", "object": "model", "owned_by": "deepseek"},
    ],
}


def _reject_probe_handler(model_id: str, message: str, *, err_type: str | None = None):
    def _handler(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": model_id}]})
        err = {"message": message}
        if err_type:
            err["type"] = err_type
        return httpx.Response(400, json={"error": err})

    return _handler


def _forbid_network(msg: str):
    def _handler(request):  # pragma: no cover
        raise AssertionError(msg)

    return _handler


async def test_reads_vllm_max_model_len(mock_httpx_transport):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json=_VLLM_MODELS)

    mock_httpx_transport(handler, target=context_probe.httpx)
    result = await discover_context_length(provider="openai_compatible", base_url="http://vllm.internal:10025/v1", api_key="sk-test", model_name="deepseekr1")
    assert result.context_length == 131072 and result.source == "models_endpoint" and result.confidence == "high"
    assert seen == ["http://vllm.internal:10025/v1/models"]


@pytest.mark.parametrize(
    "handler,kwargs,expected_len,expected_source,expected_confidence,note_substr",
    [
        (
            lambda _r: httpx.Response(200, json=_GATEWAY_MODELS),
            {"provider": "openai_compatible", "base_url": "http://gateway.internal:8010/v1", "api_key": "sk-test", "model_name": "deepseek-chat"},
            64_000, "name_heuristic", "low", None,
        ),
        (
            lambda _r: httpx.Response(200, json={"object": "list", "data": [{"id": "small-model", "max_model_len": 8192}, {"id": "big-model", "max_model_len": 1_000_000}]}),
            {"provider": "openai_compatible", "base_url": "http://gateway.internal/v1", "api_key": "", "model_name": "some-unlisted-model", "allow_name_heuristic": False},
            0, None, None, "未找到",
        ),
        (
            _reject_probe_handler("qwen3-max", "max_tokens=99999999cannot be greater than max_model_len=max_total_tokens=262144.", err_type="BadRequestError"),
            {"provider": "openai_compatible", "base_url": "http://vllm.internal/v1", "api_key": "sk-test", "model_name": "qwen3-max", "allow_error_probe": True},
            262144, "max_tokens_probe", "medium", None,
        ),
        (
            _reject_probe_handler("qwen3.7-max", "litellm.BadRequestError: DashscopeException - <400> InternalError.Algo.InvalidParameter: Range of max_tokens should be [1, 131072]."),
            {"provider": "openai_compatible", "base_url": "http://gateway.internal/v1", "api_key": "sk-test", "model_name": "qwen3.7-max", "allow_error_probe": True, "allow_name_heuristic": False},
            0, None, None, "输出上限",
        ),
        (
            lambda _r: (_ for _ in ()).throw(httpx.ConnectError("connection refused")),
            {"provider": "openai_compatible", "base_url": "http://dead.internal/v1", "api_key": "", "model_name": "claude-3-7-sonnet"},
            200_000, "name_heuristic", None, "探测失败",
        ),
        (
            _forbid_network("no HTTP call is allowed without a base_url"),
            {"provider": "anthropic", "base_url": "", "api_key": "", "model_name": "claude-sonnet-4"},
            200_000, "name_heuristic", None, None,
        ),
    ],
    ids=[
        "gateway-name-fallback", "never-borrows-unrelated", "error-probe-vllm",
        "output-cap-rejected", "unreachable-degrades", "no-base-url-skips-network",
    ],
)
async def test_discover_context_length_scenarios(
    mock_httpx_transport, handler, kwargs, expected_len, expected_source, expected_confidence, note_substr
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


async def test_ollama_uses_its_native_show_endpoint(mock_httpx_transport):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"model_info": {"general.architecture": "qwen3", "qwen3.context_length": 40960}})

    mock_httpx_transport(handler, target=context_probe.httpx)
    result = await discover_context_length(provider="ollama", base_url="http://localhost:11434/v1", api_key="", model_name="qwen3:8b")
    assert result.context_length == 40960 and result.source == "ollama_show" and calls[0] == "/api/show"


@pytest.mark.parametrize("reported", [0, -1, 12, "", None, "not-a-number", 999_999_999_999])
async def test_implausible_windows_are_rejected(mock_httpx_transport, reported):
    mock_httpx_transport(
        lambda _r: httpx.Response(200, json={"data": [{"id": "mystery-model", "max_model_len": reported}]}),
        target=context_probe.httpx,
    )
    result = await discover_context_length(
        provider="openai_compatible", base_url="http://vllm.internal/v1", api_key="", model_name="mystery-model", allow_name_heuristic=False
    )
    assert result.context_length == 0


@pytest.mark.parametrize(
    "handler,ptype,model_name,initial_extra,expected_extra",
    [
        (_forbid_network("a filled-in context_length must not trigger a probe"), "chat", "deepseekr1", {"context_length": 262144, "context_length_source": "name_heuristic"}, {"context_length": 262144}),
        (lambda _r: httpx.Response(200, json=_VLLM_MODELS), "chat", "deepseekr1", {}, {"context_length": 131072, "context_length_source": "models_endpoint"}),
        (_forbid_network("embedding providers must not be probed"), "embedding", "bge-m3", {}, {}),
    ],
    ids=["keeps-manual-value", "fills-empty-field", "skips-non-chat"],
)
async def test_save_time_autofill_behavior(mock_httpx_transport, handler, ptype, model_name, initial_extra, expected_extra):
    mock_httpx_transport(handler, target=context_probe.httpx)
    extra = dict(initial_extra)
    await _autofill_context_length("openai_compatible", ptype, "http://vllm.internal/v1", "sk", model_name, extra)
    assert extra == expected_extra


def test_name_heuristic_matches_the_frontend_table():
    for name, expected in (
        ("claude-3-7-sonnet", 200_000),
        ("gpt-4o-mini", 128_000),
        ("qwen2.5-7b-instruct", 32_768),
        ("qwen-max-latest", 128_000),
        ("gemini-2.5-pro", 1_000_000),
        ("some-inhouse-sft-v3", 0),
    ):
        assert from_name_heuristic(name)[0] == expected

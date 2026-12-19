"""Shared test doubles, builders, and fixtures for LLM subsystem tests."""
from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock
from agentscope.model import ChatResponse, ChatUsage
from tests.llm.vision_test_support import _FakeCfg

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class CaptureModel:
    """Minimal async chat model stand-in that captures incoming calls."""

    formatter = OpenAIChatFormatter()

    def __init__(
        self,
        *,
        model: str = "capture-model",
        context_size: int = 32_768,
        reply_text: str = "done",
        record_dict: bool = True,
    ) -> None:
        self.model = model
        self.context_size = context_size
        self._reply_text = reply_text
        self._record_dict = record_dict
        self.calls: list[Any] = []

    async def __call__(self, messages, tools=None, **kwargs):
        self.calls.append({"messages": messages, "tools": tools, "kwargs": kwargs} if self._record_dict else messages)
        return ChatResponse(
            content=[TextBlock(type="text", text=self._reply_text)],
            is_last=True,
            usage=ChatUsage(input_tokens=1, output_tokens=1, time=0.01),
        )

    async def count_tokens(self, messages, tools=None):
        return 1


class FakeToolkit:
    """Minimal tool collector recording registered callables, objects, and permission specs."""

    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.fns = self.tools
        self.registered: list[Any] = []
        self.permissions: dict[str, Any] = {}

    def append(self, tool) -> None:
        self.registered.append(tool)
        fn = tool._func
        self.tools[fn.__name__] = fn
        spec = getattr(tool, "dispatch_spec", None)
        if spec is not None:
            self.permissions[fn.__name__] = spec

    @property
    def fn(self):
        return self.registered[-1]._func


def tool_texts(response) -> list[str]:
    return [block.get("text", "") if isinstance(block, dict) else block.text for block in response.content]


def tool_payload(response) -> dict[str, Any]:
    block = response.content[0]
    return json.loads(block.get("text", "") if isinstance(block, dict) else block.text)


def api_status_error(
    code: int,
    cls: type[openai.APIStatusError] = openai.APIStatusError,
    *,
    message: str = "boom",
    url: str = "http://upstream/v1/chat/completions",
) -> openai.APIStatusError:
    return cls(message, response=httpx.Response(code, request=httpx.Request("POST", url)), body=None)


def make_fake_vision_provider(
    responses: list[str] | None = None,
    *,
    mode: str = "json_object",
    error: str | None = None,
):
    """Build a VisionProvider stand-in class and its shared call counter."""
    from core.models.vision.provider import VisionCallResult

    calls = {"n": 0}
    items = list(responses) if responses is not None else []

    class _FakeVisionProvider:
        def __init__(self, cfg):
            self.cfg = cfg

        async def describe(self, *args, **kwargs):
            idx = calls["n"]
            calls["n"] += 1
            if error is not None:
                return VisionCallResult(error=error)
            text = items[min(idx, len(items) - 1)]
            return VisionCallResult(text=text, mode=mode)

    return _FakeVisionProvider, calls


def stub_model_service(monkeypatch, *, main_vision: bool, provider_vision=None) -> None:
    from core.models.config import ModelConfigService

    class _Service:
        @staticmethod
        def resolve(role):
            return SimpleNamespace(extra={"supports_vision": main_vision}) if role == "main_agent" else None

        @staticmethod
        def resolve_provider(pid):
            if callable(provider_vision):
                val = provider_vision(pid)
                return None if val is None else SimpleNamespace(extra={"supports_vision": val})
            if provider_vision is None:
                return None
            return SimpleNamespace(extra={"supports_vision": provider_vision})

    monkeypatch.setattr(ModelConfigService, "get_instance", staticmethod(lambda: _Service()))


async def _async_none(*_args, **_kwargs):
    return None


@pytest.fixture
def patch_vision_bridge(monkeypatch):
    """Install a fake VisionProvider + VisionBridge config and reset singleton on teardown."""
    from core.files import artifact_bytes as shared_artifact_bytes
    from core.models.vision import service as svc

    def _install(
        responses: list[str] | None = None,
        *,
        mode: str = "json_object",
        error: str | None = None,
        disable_cache: bool = True,
        artifact_bytes: bytes | None = None,
        cfg: Any = None,
    ):
        provider_cls, calls = make_fake_vision_provider(responses, mode=mode, error=error)
        monkeypatch.setattr(svc, "VisionProvider", provider_cls)
        monkeypatch.setattr(svc, "resolve_vision_config", lambda: (_FakeCfg() if cfg is None else cfg))
        if disable_cache:
            monkeypatch.setattr(svc.VisionBridge, "_cache_get", staticmethod(_async_none))
            monkeypatch.setattr(svc.VisionBridge, "_cache_set", staticmethod(_async_none))
        if artifact_bytes is not None:
            monkeypatch.setattr(shared_artifact_bytes, "download_artifact_bytes", lambda *a, **kw: artifact_bytes)
        svc.VisionBridge._instance = None
        return svc.VisionBridge(), calls

    yield _install
    svc.VisionBridge._instance = None


@pytest.fixture
def mock_httpx_transport(monkeypatch):
    """Patch ``httpx.AsyncClient`` (or a module's ``httpx``) with an ``httpx.MockTransport``."""

    def _install(handler, *, target=httpx):
        real_client = httpx.AsyncClient

        def _factory(*args, **kwargs):
            kwargs.setdefault("transport", httpx.MockTransport(handler))
            return real_client(*args, **kwargs)

        monkeypatch.setattr(target, "AsyncClient", _factory)

    return _install


def make_tool_call(name: str, arguments: dict[str, Any], *, call_id: str | None = None):
    from agentscope.message import ToolCallBlock

    return ToolCallBlock(id=call_id or f"{name}-1", name=name, input=json.dumps(arguments, ensure_ascii=False))


def make_permission_service(
    *entries: Any,
    chat_id: str | None = "chat-1",
    user_id: str = "user-1",
    interactive: bool = True,
    approval_available: bool | None = None,
    source: str = "test",
    **runtime_kwargs: Any,
):
    from core.llm.tool_permissions import ToolPermissionService
    from core.sandbox.permissions.dispatch_models import PermissionRuntime
    from core.sandbox.permissions.tool_specs import ToolPermissionRegistry, builtin_tool_permission

    registry = ToolPermissionRegistry()
    for entry in entries:
        if isinstance(entry, str):
            spec = builtin_tool_permission(entry)
            assert spec is not None
            registry.register(entry, spec, source=source)
        else:
            name, spec = entry
            registry.register(name, spec, source=source)
    runtime = PermissionRuntime(
        chat_id=chat_id,
        user_id=user_id,
        interactive=interactive,
        approval_available=interactive if approval_available is None else approval_available,
        **runtime_kwargs,
    )
    return ToolPermissionService(registry, runtime)


from contextlib import contextmanager
from unittest.mock import patch


@contextmanager
def local_gate_context(grants=(), policy=None, *, sandbox_env: bool = False):
    from core.sandbox.permissions.models import Policy

    patches = [
        patch("core.config.local_mode.local_mode_enabled", return_value=True),
        patch("features.desktop.local.grants.grants_for_gate", return_value=list(grants)),
        patch("features.desktop.local.grants.policy_for_gate", return_value=Policy() if policy is None else policy),
    ]
    if sandbox_env:
        patches.insert(0, patch.dict("os.environ", {"SANDBOX_TOOLS_ENABLED": "true"}))
    for p in patches:
        p.start()
    try:
        yield
    finally:
        for p in reversed(patches):
            p.stop()

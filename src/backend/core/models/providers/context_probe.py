"""Automatic configuration-time discovery of a model's context window."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

MIN_PLAUSIBLE_WINDOW = 1024
MAX_PLAUSIBLE_WINDOW = 20_000_000
_ABSURD_MAX_TOKENS = 99_999_999

_WINDOW_KEYS: tuple[str, ...] = (
    "max_model_len", "context_length", "context_window",
    "max_context_length", "max_input_tokens", "max_context_tokens", "n_ctx",
)
_NESTED_KEYS: tuple[str, ...] = ("model_info", "limits", "meta", "spec", "config", "top_provider")

_CONTEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"max_model_len\s*=\s*(?:max_total_tokens\s*=\s*)?(\d+)", re.I),
    re.compile(r"maximum context length is\s*(\d+)", re.I),
    re.compile(r"context length is only\s*(\d+)", re.I),
    re.compile(r"context[_ ]window[\"\'\s:=]+(\d+)", re.I),
)
_OUTPUT_CAP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"range of max_tokens should be\s*\[\s*\d+\s*,\s*(\d+)\s*\]", re.I),
    re.compile(r"max_tokens\D{0,40}?(?:less than or equal to|at most|<=)\s*(\d+)", re.I),
)

NAME_WINDOW_RULES: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"claude", re.I), 200_000),
    (re.compile(r"gpt-4\.1|gpt-4o|gpt-4-turbo|o1|o3|o4-mini", re.I), 128_000),
    (re.compile(r"gpt-4-32k", re.I), 32_768),
    (re.compile(r"gpt-4", re.I), 8_192),
    (re.compile(r"gpt-3\.5", re.I), 16_385),
    (re.compile(r"gemini", re.I), 1_000_000),
    (re.compile(r"deepseek", re.I), 64_000),
    (re.compile(r"(qwen|通义).*(max|plus|turbo|long)", re.I), 128_000),
    (re.compile(r"qwen|通义", re.I), 32_768),
    (re.compile(r"kimi|moonshot", re.I), 200_000),
    (re.compile(r"glm-4|chatglm|智谱", re.I), 128_000),
    (re.compile(r"doubao|豆包", re.I), 128_000),
    (re.compile(r"ernie|文心", re.I), 128_000),
    (re.compile(r"yi-", re.I), 200_000),
)

SOURCE_LABELS: dict[str, str] = {
    "models_endpoint": "供应商模型列表接口",
    "ollama_show": "Ollama /api/show",
    "max_tokens_probe": "上游超限报错回报",
    "name_heuristic": "模型名族推断",
}


@dataclass
class ContextProbeResult:
    """Outcome of one context-window discovery attempt."""

    context_length: int = 0
    source: str = ""
    confidence: str = "none"
    detail: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def found(self) -> bool:
        return self.context_length > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "context_length": self.context_length,
            "source": self.source,
            "source_label": SOURCE_LABELS.get(self.source, self.source),
            "confidence": self.confidence,
            "detail": self.detail,
            "notes": list(self.notes),
        }


def _sane(value: Any) -> int:
    try:
        num = int(float(value))
    except (TypeError, ValueError):
        return 0
    return num if MIN_PLAUSIBLE_WINDOW <= num <= MAX_PLAUSIBLE_WINDOW else 0


def _pick_window(entry: Any, _depth: int = 0) -> tuple[int, str]:
    if not isinstance(entry, dict) or _depth > 2:
        return 0, ""
    for key in _WINDOW_KEYS:
        if key in entry and (value := _sane(entry[key])):
            return value, key
    for nested in _NESTED_KEYS:
        value, path = _pick_window(entry.get(nested), _depth + 1)
        if value:
            return value, f"{nested}.{path}"
    return 0, ""


def _match_entry(items: list[Any], model_name: str) -> Optional[dict]:
    target = (model_name or "").strip()
    entries = [it for it in items if isinstance(it, dict)]
    for pred in (lambda i: str(i.get("id") or "") == target, lambda i: str(i.get("id") or "").lower() == target.lower()):
        if (hit := next((it for it in entries if pred(it)), None)) is not None:
            return hit
    return entries[0] if len(entries) == 1 else None


def _auth_headers(api_key: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


async def _from_models_endpoint(base_url: str, api_key: str, model_name: str, timeout: int) -> tuple[int, str]:
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(f"{base_url.rstrip('/')}/models", headers=_auth_headers(api_key))
    if resp.status_code != 200:
        return 0, f"模型列表接口返回 HTTP {resp.status_code}"
    payload = resp.json()
    items = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(items, list) or not items:
        return 0, "模型列表接口未返回条目"
    entry = _match_entry(items, model_name)
    if entry is None:
        return 0, f"模型列表中未找到 {model_name}（共 {len(items)} 个条目）"
    window, path = _pick_window(entry)
    if not window:
        return 0, "模型列表条目中没有上下文长度字段（网关型供应商通常如此）"
    return window, f"{path}={window}"


async def _from_ollama_show(base_url: str, model_name: str, timeout: int) -> tuple[int, str]:
    root = base_url.rstrip("/")
    for suffix in ("/v1", "/api"):
        if root.endswith(suffix):
            root = root[: -len(suffix)]
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(f"{root}/api/show", json={"model": model_name})
    if resp.status_code != 200:
        return 0, f"/api/show 返回 HTTP {resp.status_code}"
    for key, value in ((resp.json() or {}).get("model_info") or {}).items():
        if key.endswith(".context_length") and (window := _sane(value)):
            return window, f"model_info.{key}={window}"
    return 0, "/api/show 未回报 context_length"


async def _from_max_tokens_probe(base_url: str, api_key: str, model_name: str, timeout: int) -> tuple[int, str]:
    url = f"{base_url.rstrip('/')}/chat/completions"
    payload = {"model": model_name, "messages": [{"role": "user", "content": "hi"}], "max_tokens": _ABSURD_MAX_TOKENS}
    texts: list[str] = []
    async with httpx.AsyncClient(timeout=timeout) as client:
        for stream in (False, True):
            resp = await client.post(url, headers=_auth_headers(api_key), json={**payload, "stream": stream})
            body = resp.text or ""
            texts.append(body)
            if "stream" not in body.lower():
                break
    blob = "\n".join(texts)
    for pattern in _CONTEXT_PATTERNS:
        if (match := pattern.search(blob)) and (window := _sane(match.group(1))):
            return window, f"上游报错含明确窗口：{match.group(0).strip()[:120]}"
    for pattern in _OUTPUT_CAP_PATTERNS:
        if match := pattern.search(blob):
            return 0, f"上游只回报了 max_tokens 上限 {match.group(1)}，那通常是输出上限而非上下文窗口，未采纳"
    return 0, "上游报错未包含可识别的窗口信息"


def from_name_heuristic(model_name: str) -> tuple[int, str]:
    """Guess context window from the model family (lowest trust)."""
    hay = (model_name or "").strip()
    if not hay:
        return 0, ""
    for pattern, window in NAME_WINDOW_RULES:
        if pattern.search(hay):
            return window, f"模型名匹配 /{pattern.pattern}/ → {window}"
    return 0, "模型名未命中任何已知模型族"


async def discover_context_length(
    *,
    provider: str,
    base_url: str,
    api_key: str,
    model_name: str,
    allow_error_probe: bool = False,
    allow_name_heuristic: bool = True,
    timeout: int = 15,
) -> ContextProbeResult:
    """Discover ``model_name``'s context window, best source first; never raises."""
    result = ContextProbeResult()
    name = (model_name or "").strip()
    if not name:
        result.notes.append("模型名为空，无法探测")
        return result

    from core.models.providers.registry import get_spec

    try:
        spec = get_spec(provider)
    except Exception:  # noqa: BLE001
        spec = None
    is_ollama = (getattr(spec, "id", "") or provider) == "ollama"

    stages: list[tuple[str, Any]] = []
    if base_url:
        if is_ollama:
            stages.append(("ollama_show", lambda: _from_ollama_show(base_url, name, timeout)))
        stages.append(("models_endpoint", lambda: _from_models_endpoint(base_url, api_key, name, timeout)))
        if allow_error_probe and not is_ollama:
            stages.append(("max_tokens_probe", lambda: _from_max_tokens_probe(base_url, api_key, name, timeout)))
    else:
        result.notes.append("未配置 base_url，跳过所有联网探测")

    for source, run in stages:
        label = SOURCE_LABELS.get(source, source)
        try:
            window, detail = await run()
        except Exception as exc:  # noqa: BLE001
            result.notes.append(f"{label}：探测失败（{type(exc).__name__}）")
            logger.debug("[context_probe] %s failed for %s: %s", source, name, exc)
            continue
        result.notes.append(f"{label}：{detail}")
        if window:
            result.context_length, result.source, result.detail = window, source, detail
            result.confidence = "medium" if source == "max_tokens_probe" else "high"
            return result

    if allow_name_heuristic:
        window, detail = from_name_heuristic(name)
        result.notes.append(f"{SOURCE_LABELS['name_heuristic']}：{detail}")
        if window:
            result.context_length, result.source, result.confidence, result.detail = window, "name_heuristic", "low", detail
    return result

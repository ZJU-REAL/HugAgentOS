"""Wiki 管线的 LLM 调用层。"""

from __future__ import annotations

import logging
import random
import re
import time
from typing import Any, Dict, Optional

import requests
from core.infra.model_output import parse_strict_json
from core.models.completions.single_turn import Endpoint, build_request, parse_response, turns

logger = logging.getLogger(__name__)

# 单次调用超时。写页阶段的输出可能上千字，给得比常规工具调用宽
_DEFAULT_TIMEOUT = 180.0
_MAX_ATTEMPTS = 3

class WikiLLMError(RuntimeError):
    """LLM 调用最终失败（已用尽重试，或遇到不可重试的错误）。"""

class WikiQuotaExceeded(RuntimeError):
    """本作业的 LLM 调用次数已达上限。"""

def _resolve_endpoint() -> Endpoint:
    try:
        from core.models.config import ModelConfigService
        svc = ModelConfigService.get_instance()
        for role in ("kb_wiki", "main_agent"):
            cfg = svc.resolve(role)
            if cfg and cfg.base_url and cfg.model_name:
                return Endpoint.from_resolved(cfg)
    except Exception as exc:  # noqa: BLE001 - 配置服务不可用时退到主模型，不阻断管线
        logger.warning("Wiki 模型角色解析失败，回落主模型: %s", exc)
    from features.knowledge.enrichment import resolve_main_model_config
    base_url, api_key, model_name = resolve_main_model_config()
    return Endpoint(base_url=base_url, api_key=api_key, model_name=model_name)

def wiki_model_configured() -> bool:
    endpoint = _resolve_endpoint()
    return bool(endpoint.base_url and endpoint.model_name)

class LLMBudget:
    """一个作业的调用预算，跨阶段共享一个实例。"""

    def __init__(self, max_calls: int) -> None:
        self.max_calls = max(1, int(max_calls))
        self.calls = 0
        self.prompt_chars = 0
        self.completion_chars = 0

    def check(self) -> None:
        if self.calls >= self.max_calls:
            raise WikiQuotaExceeded(f"本次 Wiki 生成的模型调用次数已达上限 {self.max_calls}")

    def record(self, prompt_chars: int, completion_chars: int) -> None:
        self.calls += 1
        self.prompt_chars += prompt_chars
        self.completion_chars += completion_chars

    def snapshot(self) -> Dict[str, int]:
        return {"llm_calls": self.calls, "prompt_chars": self.prompt_chars, "completion_chars": self.completion_chars}

def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, (requests.Timeout, requests.ConnectionError)):
        return True
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        status = exc.response.status_code
        return status == 429 or status >= 500
    return False

def _repair_literal_newlines(text: str) -> str:
    out = []
    in_string = False
    escaped = False
    for ch in text:
        if escaped:
            out.append(ch)
            escaped = False
            continue
        if ch == "\\":
            out.append(ch)
            escaped = True
            continue
        if ch == '"':
            in_string = not in_string
            out.append(ch)
            continue
        if in_string and ch == "\n":
            out.append("\\n")
            continue
        if in_string and ch == "\r":
            continue
        if in_string and ch == "\t":
            out.append("\\t")
            continue
        out.append(ch)
    return "".join(out)

def parse_json_object(raw: str) -> Optional[Dict[str, Any]]:
    """尽最大努力把模型输出解析成 dict；实在解析不出返回 None。"""
    if not raw:
        return None
    parsed = parse_strict_json(raw) or parse_strict_json(_repair_literal_newlines(raw))
    if parsed is None:
        logger.warning("Wiki LLM 输出无法解析为 JSON（前 200 字）: %s", raw[:200])
    return parsed

def call_llm(
    *,
    system: Optional[str],
    user: str,
    budget: Optional[LLMBudget] = None,
    temperature: float = 0.2,
    max_tokens: int = 4096,
    timeout: float = _DEFAULT_TIMEOUT,
    purpose: str = "wiki",
) -> str:
    """跑一次对话补全，返回正文。"""
    if budget is not None:
        budget.check()
    endpoint = _resolve_endpoint()
    if not endpoint.base_url or not endpoint.model_name:
        raise WikiLLMError("未配置 Wiki 生成模型：请在模型管理中为「知识库 Wiki 实体抽取」角色绑定供应商")
    url, headers, payload = build_request(
        endpoint, turns(user, system), temperature=temperature, max_tokens=max_tokens
    )
    last_exc: Optional[Exception] = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=timeout)
            response.raise_for_status()
            cleaned = parse_response(endpoint, response.json()).text
            if budget is not None:
                budget.record(len(system or "") + len(user), len(cleaned))
            return cleaned
        except Exception as exc:  # noqa: BLE001 - 统一分类后决定是否重试
            last_exc = exc
            if not _is_transient(exc) or attempt == _MAX_ATTEMPTS:
                break
            backoff = min(2**attempt, 8) + random.uniform(0, 0.5)
            logger.warning("Wiki LLM 调用失败（%s，第 %d/%d 次），%.1fs 后重试: %s", purpose, attempt, _MAX_ATTEMPTS, backoff, exc)
            time.sleep(backoff)
    raise WikiLLMError(f"Wiki 模型调用失败（{purpose}）: {last_exc}")

def call_llm_json(
    *,
    system: Optional[str],
    user: str,
    budget: Optional[LLMBudget] = None,
    temperature: float = 0.1,
    max_tokens: int = 4096,
    purpose: str = "wiki",
) -> Optional[Dict[str, Any]]:
    """跑一次调用并解析成 dict；调用或解析失败都返回 None。"""
    try:
        raw = call_llm(
            system=system,
            user=user,
            budget=budget,
            temperature=temperature,
            max_tokens=max_tokens,
            purpose=purpose,
        )
    except WikiQuotaExceeded:
        raise
    except WikiLLMError as exc:
        logger.warning("Wiki 阶段 %s 调用失败，按空结果降级: %s", purpose, exc)
        return None
    return parse_json_object(raw)

def split_summary_line(text: str) -> tuple[str, str]:
    """拆出 ``SUMMARY: ...`` 首行与其后的正文。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return "", ""
    first, _, rest = cleaned.partition("\n")
    match = re.match(r"^\s*SUMMARY\s*[:：]\s*(.*)$", first, flags=re.IGNORECASE)
    if match:
        return match.group(1).strip(), rest.strip()
    return "", cleaned

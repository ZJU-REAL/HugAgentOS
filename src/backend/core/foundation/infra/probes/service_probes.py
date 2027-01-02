"""External-service connectivity probes and config utilities (shared by CE/EE).

Used by `api/routes/v1/service_configs.py` (EE system console) and `api/routes/v1/me_system.py`
(CE personal system settings). The CE derived tree has no service_configs.py, so these
functions must live in core (CE-safe), not in the EE route file.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

import httpx
from core.foundation.config.store import system_config

from extensions.mcp_servers.constants import (
    BAIDU_SEARCH_URL,
    DEEPSEEK_SEARCH_URL,
    LANGSEARCH_SEARCH_URL,
    TAVILY_SEARCH_URL,
)

logger = logging.getLogger(__name__)


def mask_secret(value: Optional[str]) -> Optional[str]:
    if not value or len(value) <= 8:
        return "****" if value else None
    return value[:4] + "****" + value[-4:]


def config_row_to_dict(cfg: dict, mask: bool = True) -> dict:
    """SystemConfigService row → API response dict (is_secret entries masked as needed)."""
    result = dict(cfg)
    if mask and cfg.get("is_secret") and cfg.get("config_value"):
        result["config_value"] = mask_secret(cfg["config_value"])
    return result


async def _probe(
    method: str, url: str, error_of: Callable[[httpx.Response], Optional[str]], **request
) -> dict:
    """Send one request; ``error_of`` names what is wrong with its response, None when it passes."""
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await getattr(client, method)(url, **request)
        latency = int((time.monotonic() - start) * 1000)
        error = error_of(resp)
    except Exception as exc:
        latency = int((time.monotonic() - start) * 1000)
        error = str(exc)
    return {"success": error is None, "latency_ms": latency, "error": error}


def _http_error(resp: httpx.Response) -> Optional[str]:
    return None if resp.status_code == 200 else f"HTTP {resp.status_code}: {resp.text[:200]}"


async def test_http_health(base_url: str) -> dict:
    """Simple HTTP GET connectivity check."""
    return await _probe(
        "get",
        base_url.rstrip("/"),
        lambda resp: None if resp.status_code < 500 else f"HTTP {resp.status_code}",
    )


async def test_tavily(api_key: str) -> dict:
    """Test Tavily API key by making a minimal search request."""
    return await _probe(
        "post",
        TAVILY_SEARCH_URL,
        _http_error,
        json={"api_key": api_key, "query": "test", "max_results": 1},
    )


async def test_baidu(api_key: str) -> dict:
    """Test Baidu AI Search API key by making a minimal search request."""
    return await _probe(
        "post",
        BAIDU_SEARCH_URL,
        _http_error,
        headers={
            "Content-Type": "application/json",
            "X-Appbuilder-Authorization": f"Bearer {api_key}",
        },
        json={
            "messages": [{"content": "test", "role": "user"}],
            "search_source": "baidu_search_v2",
            "resource_type_filter": [{"type": "web", "top_k": 1}],
        },
    )


async def test_langsearch(api_key: str) -> dict:
    """Test a LangSearch API key with a minimal Web Search request."""

    def error_of(resp: httpx.Response) -> Optional[str]:
        if error := _http_error(resp):
            return error
        data = resp.json()
        if data.get("code") in (200, "200"):
            return None
        return f"LangSearch API {data.get('code')}: {data.get('msg') or 'unknown API error'}"

    return await _probe(
        "post",
        LANGSEARCH_SEARCH_URL,
        error_of,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"query": "test", "freshness": "noLimit", "summary": False, "count": 1},
    )


async def test_deepseek_search(api_key: str) -> dict:
    """Test a DeepSeek API key with a minimal Search request."""

    def error_of(resp: httpx.Response) -> Optional[str]:
        if error := _http_error(resp):
            return error
        if isinstance(resp.json().get("results"), list):
            return None
        return "DeepSeek Search 响应缺少 results 数组"

    return await _probe(
        "post",
        DEEPSEEK_SEARCH_URL,
        error_of,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"query": "test", "count": 1},
    )


def _untested(error: str, **more: Any) -> dict:
    return {"success": False, "error": error, "latency_ms": 0, **more}


async def test_service_group(group_key: str) -> dict:
    """Run one connectivity test for a group (reading the current SystemConfigService config).

    ``configured`` is False in the result when there is nothing to connect to.

    Supports knowledge_base / file_parser / internet_search; other groups return
    "unsupported". Shared by service_configs (EE) and me_system (CE).
    """
    svc = system_config.SystemConfigService.get_instance()

    if group_key == "knowledge_base":
        from core.foundation.infra.probes.edition import test_external_knowledge

        provider = (svc.get("knowledge_base.provider") or "").strip().lower()
        if provider in {"custom", "local"}:
            return {
                "success": True,
                "latency_ms": 0,
                "error": None,
                "skipped": True,
                "message": "平台自建知识库模式无需测试外部连接",
            }
        selected = provider if provider in {"dify", "fastgpt", "weknora"} else "dify"
        url = svc.get(f"knowledge_base.{selected}.url")
        api_key = svc.get(f"knowledge_base.{selected}.api_key")
        if selected == "dify":
            url = url or svc.get("knowledge_base.url")
            api_key = api_key or svc.get("knowledge_base.api_key")
        if not url:
            return _untested("URL 未配置", configured=False)
        return await test_external_knowledge(url, api_key or "")

    if group_key == "file_parser":
        url = svc.get("file_parser.api_url")
        if not url:
            return _untested("URL 未配置", configured=False)
        return await test_http_health(url)

    if group_key == "internet_search":
        engine = (svc.get("internet_search.engine") or "tavily").strip().lower()
        engines = {
            "baidu": ("百度搜索", test_baidu),
            "langsearch": ("LangSearch", test_langsearch),
            "deepseek": ("DeepSeek Search", test_deepseek_search),
            "tavily": ("Tavily", test_tavily),
        }
        if engine not in engines:
            return _untested(f"不支持的搜索引擎: {engine}")
        label, probe = engines[engine]
        api_key = svc.get(f"internet_search.{engine}_api_key")
        return await probe(api_key) if api_key else _untested(f"{label} API Key 未配置", configured=False)

    return _untested("不支持的分组")

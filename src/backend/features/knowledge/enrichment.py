from __future__ import annotations
import os
import re
import time
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Sequence
logger = logging.getLogger(__name__)

# 单篇文档同时在途的抽词 / 造问请求数。每篇各有自己的额度，大文档不会让小文档排在它后面；
# 全进程上限是它乘以 KB_INDEX_CONCURRENCY。
_PARALLEL_CALLS_PER_DOCUMENT = 4
_RATE_LIMIT_ATTEMPTS = 3

def enrich_chunks(contents: Sequence[str], *, keywords: int, questions: int) -> tuple[list[list[str]], list[list[str]]]:
    """为一篇文档的每个分块抽关键词、造检索问题，按分块顺序返回；数量为 0 的那项全是空列表。"""
    with ThreadPoolExecutor(_PARALLEL_CALLS_PER_DOCUMENT, thread_name_prefix="kb-enrich") as pool:
        def run_all(produce: Callable[[str, int], list[str]], count: int):
            if count <= 0:
                return [[] for _ in contents]
            return pool.map(lambda content: produce(content, count), contents)
        tags, asked = run_all(extract_keywords_llm, keywords), run_all(generate_questions_llm, questions)
        return list(tags), list(asked)

def _strip_markdown(text: str) -> str:
    text = text.strip()
    text = re.sub(r'\*+', '', text)
    text = re.sub(r'^#+\s*', '', text, flags=re.MULTILINE)
    text = re.sub(r'^[\-\*]\s*', '', text, flags=re.MULTILINE)
    return text.strip()

def resolve_main_endpoint():
    """main_agent 端点，带上它说的协议——KB 的两处抽取都得走对那条线。"""
    from core.models.completions.single_turn import Endpoint
    try:
        from core.models.config import ModelConfigService
        cfg = ModelConfigService.get_instance().resolve("main_agent")
        if cfg and cfg.base_url and cfg.model_name:
            return Endpoint.from_resolved(cfg)
    except Exception:
        pass
    base_url, api_key, model_name = resolve_main_model_config()
    return Endpoint(base_url=base_url, api_key=api_key, model_name=model_name)

def resolve_main_model_config() -> tuple[str, str, str]:
    """Resolve main_agent model config from DB, with env fallback."""
    try:
        from core.models.config import ModelConfigService
        cfg = ModelConfigService.get_instance().resolve("main_agent")
        if cfg:
            return cfg.base_url.rstrip("/"), cfg.api_key, cfg.model_name
    except Exception:
        pass
    return (os.getenv("MODEL_URL", "").rstrip("/"), os.getenv("API_KEY", ""), os.getenv("BASE_MODEL_NAME", ""),)

def call_main_model(*, system: str, user: str, temperature: float, max_tokens: int, timeout: int = 30) -> str:
    """跑一次主模型补全；未配置时返回空串，调用方按「这一步没产出」处理。"""
    import requests as _requests
    from core.models.completions.single_turn import build_request, parse_response, turns
    endpoint = resolve_main_endpoint()
    if not endpoint.base_url or not endpoint.model_name:
        return ""
    url, headers, payload = build_request(
        endpoint, turns(user, system), temperature=temperature, max_tokens=max_tokens
    )
    for attempt in range(1, _RATE_LIMIT_ATTEMPTS + 1):
        resp = _requests.post(url, headers=headers, json=payload, timeout=timeout)
        if resp.status_code != 429 or attempt == _RATE_LIMIT_ATTEMPTS:
            break
        time.sleep(2 ** attempt)
    resp.raise_for_status()
    return parse_response(endpoint, resp.json()).text

def extract_keywords_llm(content: str, count: int) -> list[str]:
    """Call configured LLM to extract keywords from a text chunk."""
    try:
        raw = _strip_markdown(
            call_main_model(
                system=(
                    "你是关键词提取工具。"
                    "输出规则：只输出关键词，用英文逗号分隔，不要编号，不要解释，不要分析过程。"
                    "示例输出：数字化转型,产业升级,人工智能"
                ),
                user=f"从以下文本提取{count}个关键词，直接输出逗号分隔的关键词：\n\n{content[:2000]}",
                temperature=0.1,
                max_tokens=200,
            )
        )
        lines = [ln.strip() for ln in raw.split("\n") if ln.strip()]
        best_line = next((ln for ln in reversed(lines) if ("," in ln or "，" in ln) and len(ln) < 500), raw)
        keywords = [kw.strip() for kw in best_line.replace("，", ",").split(",") if kw.strip() and len(kw.strip()) < 30]
        return keywords[:count]
    except Exception as exc:
        logger.warning("LLM keyword extraction failed: %s", exc)
        return []

def generate_questions_llm(content: str, count: int) -> list[str]:
    """Call configured LLM to generate retrieval questions for a text chunk."""
    try:
        raw = _strip_markdown(
            call_main_model(
                system=(
                    "你是问题生成工具。"
                    "输出规则：每行一个问题，不要编号，不要解释，不要分析过程。直接输出问题本身。"
                    "示例输出：\n什么是数字化转型？\n如何申报产业升级项目？"
                ),
                user=f"根据以下文本生成{count}个检索问题，每行一个：\n\n{content[:2000]}",
                temperature=0.3,
                max_tokens=500,
            )
        )
        questions = []
        for q in raw.split("\n"):
            q = q.strip().lstrip("0123456789.、）)-— ").strip()
            if len(q) >= 5 and not q.startswith(("分析", "角色", "任务", "输出", "规则", "示例")):
                questions.append(q)
        return questions[:count]
    except Exception as exc:
        logger.warning("LLM question generation failed: %s", exc)
        return []

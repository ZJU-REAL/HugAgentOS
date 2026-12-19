"""L1 Profile Memory — bounded markdown profile memory."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional

from core.config.settings import settings
from core.memory.audit import record as audit_record
from core.memory.context import MemoryContext
from core.memory.sanitizer import sanitize

logger = logging.getLogger(__name__)

_FIELD_LINE_RE = re.compile(r"^\s*-?\s*\*\*([^*]+?)\*\*\s*[:：]\s*(.+?)\s*$")

COMPACT_PROMPT = """你收到一份用户档案 markdown，超过字符上限。请压缩到 {max_chars} 字符以内，保留事实密度最高的信息，丢弃重复与过时内容。

【保留优先级（从高到低）】
1. 身份（姓名、单位、部门、岗位）
2. 稳定偏好（输出格式、语言风格、禁忌）
3. 长期关注的业务领域（前 3 项）

【丢弃】
- 同类事实的重复表述，保留最新/最具体的一条
- 明确的一次性任务痕迹（"上次帮我做 Q3 分析"）

【输出】
直接返回压缩后的 markdown 文本，不要任何额外解释，不要加代码块标记。

原档案：
{content}
"""


def _parse_profile(md: str) -> list[dict]:
    entries: list[dict] = []
    for raw in (md or "").splitlines():
        m = _FIELD_LINE_RE.match(raw)
        if m:
            entries.append({"key": m.group(1).strip(), "value": m.group(2).strip()})
        elif raw.strip():
            entries.append({"key": None, "raw": raw})
    return entries


def _serialize_profile(entries: list[dict]) -> str:
    return "\n".join(
        f"- **{e['key']}**: {e['value']}" if e.get("key") else e["raw"]
        for e in entries
        if e.get("key") or e.get("raw")
    )


async def get(user_id: str, workspace_id: str = "default") -> str:
    """Async read of the L1 profile."""
    if not user_id:
        return ""
    try:
        return await asyncio.get_running_loop().run_in_executor(None, get_sync, user_id, workspace_id)
    except Exception as exc:
        logger.warning("[profile_memory] async get failed user=%s ws=%s: %s", user_id, workspace_id, exc)
        return ""


def get_sync(user_id: str, workspace_id: str = "default") -> str:
    """Synchronous read of the L1 profile."""
    if not user_id:
        return ""
    try:
        from core.memory.profile_store import read_snapshot

        return read_snapshot(user_id, workspace_id).content_md
    except Exception as exc:
        logger.warning("[profile_memory] get_sync failed user=%s ws=%s: %s", user_id, workspace_id, exc)
        return ""


async def upsert_fields(
    ctx: MemoryContext,
    fields: list[tuple[str, str, Optional[str]]],
    *,
    strict: bool = False,
) -> list[dict]:
    """Sanitize and batch-upsert profile fields; return only the fields that actually changed."""
    if not ctx.user_id or not fields:
        return []
    prepared: list[dict] = []
    for key, value, reason in fields:
        if not key or not value:
            continue
        san = sanitize(value)
        if san.reject:
            await audit_record(ctx, action="write_rejected", layer="L1", reason=f"sanitizer hits: {','.join(san.hits)}")
            continue
        prepared.append({"key": key, "value": san.text, "reason": reason, "hits": san.hits})
    if not prepared:
        return []
    try:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, _upsert_fields_sync, ctx, prepared, loop)
    except Exception as exc:
        logger.warning("[profile_memory] upsert_fields failed user=%s n=%d: %s", ctx.user_id, len(prepared), exc)
        if strict:
            raise
        return []


def _schedule_compact(ctx: MemoryContext, loop: Optional[asyncio.AbstractEventLoop]) -> None:
    """Enqueue durable profile compaction."""
    try:
        from core.memory.outbox import enqueue_profile_compaction

        enqueue_profile_compaction(ctx)
    except Exception as exc:
        logger.warning("[profile_memory] durable compact enqueue failed: %s", exc)


def _upsert_fields_sync(
    ctx: MemoryContext, prepared: list[dict], loop: Optional[asyncio.AbstractEventLoop] = None,
) -> list[dict]:
    from core.memory.profile_store import mutate_profile

    max_chars = settings.memory.profile_max_chars

    def _apply(current: str) -> tuple[str, list[dict]]:
        applied: list[dict] = []
        entries = _parse_profile(current)
        index = {e["key"]: e for e in entries if e.get("key")}
        for item in prepared:
            key, value = item["key"], item["value"]
            existing = index.get(key)
            if existing is None:
                entry = {"key": key, "value": value}
                entries.append(entry)
                index[key] = entry
                applied.append({**item, "action": "write"})
            elif existing["value"] != value:
                existing["value"] = value
                applied.append({**item, "action": "update"})
        return _serialize_profile(entries), applied

    mutation = mutate_profile(ctx.user_id, ctx.workspace_id, _apply, effect_id=ctx.effect_id)
    applied = mutation.value
    if not applied:
        return []
    for item in applied:
        _audit_sync_safe(ctx, item["action"], item["hits"], item["reason"], item["value"])
    if len(mutation.snapshot.content_md) > max_chars:
        _schedule_compact(ctx, loop)
    return [{"key": i["key"], "value": i["value"], "action": i["action"]} for i in applied]


async def patch(ctx: MemoryContext, patch_text: str, reason: Optional[str] = None) -> bool:
    """Append free text to the profile; prefer ``upsert_fields``."""
    if not ctx.user_id or not patch_text:
        return False
    result = sanitize(patch_text)
    if result.reject:
        await audit_record(ctx, action="write_rejected", layer="L1", reason=f"sanitizer hits: {','.join(result.hits)}")
        return False
    try:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, _patch_sync, ctx, result.text, reason, result.hits, loop)
    except Exception as exc:
        logger.warning("[profile_memory] patch failed user=%s: %s", ctx.user_id, exc)
        return False


def _patch_sync(
    ctx: MemoryContext,
    clean_text: str,
    reason: Optional[str],
    sanitizer_hits: list[str],
    loop: Optional[asyncio.AbstractEventLoop] = None,
) -> bool:
    from core.memory.profile_store import mutate_profile

    def _append(current: str) -> tuple[str, bool]:
        return (f"{current}\n- {clean_text}".strip() if current else f"- {clean_text}"), True

    mutation = mutate_profile(ctx.user_id, ctx.workspace_id, _append)
    _audit_sync_safe(ctx, "write", sanitizer_hits, reason, clean_text)
    if len(mutation.snapshot.content_md) > settings.memory.profile_max_chars:
        _schedule_compact(ctx, loop)
    return True


def _audit_sync_safe(ctx, action, hits, reason, content) -> None:
    from core.memory.audit import record_sync

    record_sync(ctx, action, "L1", content=content, reason=reason or (f"sanitizer: {','.join(hits)}" if hits else None))


async def compact(ctx: MemoryContext, *, strict: bool = False) -> bool:
    """Compress the profile with revision CAS, recomputing from fresh content on conflict."""
    if not settings.memory.enabled:
        return False
    from core.memory.profile_store import commit_snapshot, read_snapshot

    max_chars = settings.memory.profile_max_chars
    loop = asyncio.get_running_loop()

    for attempt in range(4):
        snapshot = await loop.run_in_executor(None, read_snapshot, ctx.user_id, ctx.workspace_id)
        if ctx.effect_id and ctx.effect_id in snapshot.effect_receipts:
            return bool(snapshot.effect_receipts[ctx.effect_id])
        current = snapshot.content_md
        if not current or len(current) <= max_chars:
            return False
        try:
            compressed = await _run_compact_llm(current, max_chars)
        except Exception as exc:
            logger.warning("[profile_memory] compact LLM call failed: %s", exc)
            if strict:
                raise
            return False
        if not compressed or len(compressed) > max_chars * 1.1:
            logger.warning("[profile_memory] compact result invalid (len=%d > %d*1.1)", len(compressed) if compressed else 0, max_chars)
            if strict:
                raise RuntimeError("profile compaction returned an invalid result")
            return False
        receipts = dict(snapshot.effect_receipts)
        if ctx.effect_id:
            receipts[ctx.effect_id] = True
            if len(receipts) > 200:
                receipts = dict(list(receipts.items())[-200:])
        if await loop.run_in_executor(None, lambda: commit_snapshot(snapshot, compressed, compacted=True, effect_receipts=receipts)):
            await audit_record(ctx, action="update", layer="L1", reason="compacted", content=compressed)
            return True
        logger.info("[profile_memory] compact CAS conflict, recomputing from fresh revision (attempt=%d)", attempt + 1)

    logger.warning("[profile_memory] compact CAS retries exhausted user=%s", ctx.user_id)
    if strict:
        raise RuntimeError("profile compaction CAS retries exhausted")
    return False


async def _run_compact_llm(content: str, max_chars: int) -> str:
    """Call the dedicated memory LLM client for compaction."""
    from core.memory.extractors._base import _resolve_memory_model_config
    from openai import AsyncOpenAI

    base_url, api_key, model_name = _resolve_memory_model_config()
    if not base_url or not api_key or not model_name:
        raise RuntimeError("memory LLM config incomplete for compact")
    client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=30.0)
    resp = await client.chat.completions.create(
        model=model_name,
        messages=[{"role": "user", "content": COMPACT_PROMPT.format(max_chars=max_chars, content=content)}],
        temperature=0.1,
        max_tokens=min(max_chars, 2000),
    )
    return (resp.choices[0].message.content or "").strip()


async def delete_field(ctx: MemoryContext, key: str) -> bool:
    """Remove one field from the profile."""
    if not ctx.user_id or not key:
        return False
    try:
        removed = await asyncio.get_running_loop().run_in_executor(None, _delete_field_sync, ctx, key)
    except Exception as exc:
        logger.warning("[profile_memory] delete_field failed user=%s key=%s: %s", ctx.user_id, key, exc)
        return False
    if removed:
        await audit_record(ctx, action="forget", layer="L1", reason=f"user removed field {key}")
    return removed


def _delete_field_sync(ctx: MemoryContext, key: str) -> bool:
    from core.memory.profile_store import mutate_profile

    def _remove(current: str) -> tuple[str, bool]:
        entries = _parse_profile(current)
        kept = [e for e in entries if e.get("key") != key]
        return (current, False) if len(kept) == len(entries) else (_serialize_profile(kept), True)

    return mutate_profile(ctx.user_id, ctx.workspace_id, _remove).value


async def delete(ctx: MemoryContext) -> bool:
    """Delete the profile for the given user+workspace and write one forget audit row."""
    try:
        deleted = await asyncio.get_running_loop().run_in_executor(None, _delete_sync, ctx.user_id, ctx.workspace_id)
    except Exception as exc:
        logger.warning("[profile_memory] delete failed user=%s: %s", ctx.user_id, exc)
        return False
    if deleted:
        await audit_record(ctx, action="forget", layer="L1", reason="user requested forget")
    return deleted


def _delete_sync(user_id: str, workspace_id: str) -> bool:
    from core.memory.profile_store import delete_profile

    return delete_profile(user_id, workspace_id)

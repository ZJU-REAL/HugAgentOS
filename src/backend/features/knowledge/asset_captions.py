"""asset captions responsibilities."""
from __future__ import annotations
from typing import Sequence
import logging
logger = logging.getLogger(__name__)
import os

CAPTION_FOCUS = (
    "这是文档中的插图，识别结果会被向量化用于知识库检索。请重点覆盖："
    "图的类型（照片/流程图/架构图/折线图/柱状图/表格截图等）、"
    "图中出现的全部文字与数字（坐标轴、图例、标签、单位）、"
    "以及图所反映的关键结论或趋势。读不出来的一律写进 uncertainty，不要猜。"
)

MAX_TEXT_CONTENT_CHARS = max(200, int(os.getenv("KB_ASSET_TEXT_MAX_CHARS", "4000")))

CAPTION_BATCH = max(1, int(os.getenv("KB_ASSET_CAPTION_BATCH", "2")))

MAX_CAPTIONS_PER_DOC = int(os.getenv("KB_ASSET_CAPTION_MAX_PER_DOC", "200"))

def vision_available() -> bool:
    """当前是否有可用的图像理解模型（视觉桥）。"""
    try:
        from core.models.vision import is_available
        return is_available()
    except Exception as exc:  # noqa: BLE001 — 视觉桥不可用不该让索引失败
        logger.debug("视觉桥可用性判定失败，按不可用处理: %s", exc)
        return False

def describe_batch(images: list, loop=None) -> list:
    """把一批图交给视觉桥识别。返回与输入等长的结果列表（失败位为 None）。"""
    import asyncio
    import functools
    from core.models.vision import get_vision_bridge
    bridge = get_vision_bridge()
    if loop is not None and not loop.is_closed():
        future = asyncio.run_coroutine_threadsafe(bridge.describe_many(images, focus=CAPTION_FOCUS), loop)
        return future.result()
    try:
        import anyio.from_thread
        return anyio.from_thread.run(functools.partial(bridge.describe_many, images, focus=CAPTION_FOCUS))
    except RuntimeError as exc:
        logger.debug("视觉桥回宿主循环不可用，改用临时循环且不走缓存: %s", exc)

    async def _uncached() -> list:
        tasks = [bridge.describe(data, mime, focus=CAPTION_FOCUS, use_cache=False) for data, mime in images]
        return list(await asyncio.gather(*tasks))
    return asyncio.run(_uncached())

def merge_text_content(existing: str, ocr_text: str) -> str:
    """图注 + OCR 转写合成检索用文本，去重后截断。"""
    parts: list[str] = []
    for part in ((existing or "").strip(), (ocr_text or "").strip()):
        if part and part not in parts:
            parts.append(part)
    merged = "\n".join(parts)
    return merged[:MAX_TEXT_CONTENT_CHARS]

def evidence_digest(result) -> dict:
    """留档进 ``extra_data`` 的证据摘要。"""
    evidence = result.evidence
    return {
        "summary": evidence.summary,
        "scene": evidence.semantics.scene,
        "intent": evidence.semantics.intent,
        "entities": [e.model_dump(exclude_none=True) for e in evidence.semantics.entities],
        "relations": [r.model_dump(exclude_none=True) for r in evidence.semantics.relations],
        "uncertainty": list(evidence.uncertainty),
        "meta": result.to_meta(),
    }

def generate_captions(db, assets: Sequence, *, loop=None) -> int:
    """给资产补上图像理解结果：``caption`` 写概述，``text_content`` 并入 OCR 转写。"""
    if not assets:
        return 0
    if not vision_available():
        logger.info("视觉桥不可用（未指派 vision 角色且主模型不支持读图），跳过图生文；图注仍会入索引")
        for row in assets:
            row.caption_status = "skipped"
        db.commit()
        return 0
    from core.files.storage import get_storage
    storage = get_storage()
    images = [a for a in assets if a.kind == "image"]
    budget, overflow = images[:MAX_CAPTIONS_PER_DOC], images[MAX_CAPTIONS_PER_DOC:]
    # 没轮到的显式标注，让"上限生效"在数据里看得见，而不是像视觉模型什么都没返回。
    for row in overflow + [a for a in assets if a.kind != "image"]:
        row.caption_status = "skipped"
    if overflow:
        logger.warning("文档图片数 %d 超过单文档图生文上限 %d，超出部分仅用图注索引", len(images), MAX_CAPTIONS_PER_DOC,)
    done = 0
    for offset in range(0, len(budget), CAPTION_BATCH):
        chunk = budget[offset : offset + CAPTION_BATCH]
        payloads: list = []
        pending: list = []
        for row in chunk:
            try:
                data = storage.download_bytes(row.storage_key)
            except Exception as exc:  # noqa: BLE001 — 单张读不出来不该拖垮整篇
                logger.warning("资产 %s 读取失败，跳过图生文: %s", row.asset_id, exc)
                row.caption_status = "failed"
                continue
            payloads.append((data, row.mime_type))
            pending.append(row)
        if not payloads:
            continue
        try:
            results = describe_batch(payloads, loop)
        except Exception as exc:  # noqa: BLE001 — 整批失败也只降级，正文索引已经好了
            logger.warning("视觉桥调用失败，该批 %d 张仅用图注索引: %s", len(pending), exc)
            for row in pending:
                row.caption_status = "failed"
            continue
        for row, result in zip(pending, results):
            if result is None:
                row.caption_status = "failed"
                continue
            evidence = result.evidence
            summary = (evidence.summary or "").strip()
            row.caption = summary
            row.text_content = merge_text_content(row.text_content, evidence.ocr.full_text)
            meta = dict(row.extra_data or {})
            meta["vision"] = evidence_digest(result)
            row.extra_data = meta
            row.caption_status = "completed" if summary else "failed"
            if summary:
                done += 1
    # 这里给 ``extra_data`` 赋的是**新字典**（不是原地改键），SQLAlchemy 的属性事件能
    # 直接捕获，不需要 flag_modified —— 那个只有原地改 JSON 才必须。
    db.commit()
    logger.info("图生文完成 %d/%d", done, len(budget))
    return done

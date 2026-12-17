"""processing responsibilities."""
from __future__ import annotations
from core.infra.time import utc_now
from typing import Optional
import logging
logger = logging.getLogger(__name__)
from features.knowledge import enrichment

def update_document_status(document_id: str, status: str, error: Optional[str] = None) -> None:
    """Update the indexing_status of a document in the DB.

    On failure, write the error reason into extra_data (the metadata JSON column) so the frontend/admin console can see the
    failure reason without digging through logs; for non-failure statuses, clear the historical error marker to avoid a stale error lingering after a successful re-index.
    """
    try:
        from sqlalchemy.orm.attributes import flag_modified

        from core.db.engine import SessionLocal
        from features.knowledge.models import KBDocument
        db = SessionLocal()
        try:
            doc = db.query(KBDocument).filter(KBDocument.document_id == document_id).first()
            if doc:
                doc.indexing_status = status
                meta = dict(doc.extra_data or {})
                if status == "failed" and error:
                    meta["indexing_error"] = error[:1000]
                    meta["indexing_failed_at"] = utc_now().isoformat()
                else:
                    meta.pop("indexing_error", None)
                    meta.pop("indexing_failed_at", None)
                # 终态就不再是任何 worker 的在飞任务了，认领痕迹一并清掉，
                # 免得下次重排时被僵尸回收逻辑看见半截旧心跳
                meta.pop("indexing_claimed_by", None)
                meta.pop("indexing_heartbeat", None)
                doc.extra_data = meta
                flag_modified(doc, "extra_data")
                db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("Failed to update document status: %s", exc)


def vectorise_document_background(
    document_id: str,
    kb_id: str,
    user_id: str,
    title: str,
    file_bytes: bytes,
    mime_type: str,
    chunk_method: str,
    db_url: str,
    indexing_config: Optional[dict] = None,
    index_modes: Optional[list[str]] = None,
    loop=None,
) -> None:
    """Background task: parse document -> build parent-child chunks -> write to Milvus + DB.

    ``loop``：调度这次索引的宿主事件循环，由常驻 worker 传入（见
    ``core/kb/index_worker.py``）。索引跑在 worker 自己的线程池里——那不是 anyio 的
    工作线程，没有回到宿主循环的通路，所以图像理解需要显式拿到它。经 BackgroundTasks
    进来的调用方不传，走 anyio 那条路即可。

    按知识库的索引模式分两路：``rag`` 决定要不要向量化并写 Milvus，``wiki`` 决定
    索引完成后要不要排 Wiki 生成作业。**分块（KBChunk）两种模式都要写**——Wiki 的
    引文标注按 chunk 走、回溯原文按 chunk 直取，脱离分块无从谈起。
    """
    try:
        from features.knowledge.kb_assets import multimodal_indexing_enabled
        from features.knowledge.kb_parser import parse_and_chunk_rich
        from features.knowledge.vector_client import get_or_create_collection
        from core.models.embedding import embed_batch
        from features.knowledge.kb_vector import build_sparse_text
        from features.knowledge.vector_indexing import (
            build_question_rows, delete_document_vectors, insert_rows,
        )
        from features.knowledge.vector_fields import truncate_utf8
        from features.knowledge.constants import TAGS_FIELD_MAX_BYTES
        from features.knowledge.constants import TITLE_FIELD_MAX_BYTES
        from core.db.engine import SessionLocal
        from features.knowledge.models import KBChunk

        # 调用方手上都有 KBSpace，能传就传：批量上传时每篇再开一次 session 去
        # 重读同一行，会和并发的索引任务一起把连接池顶满（实测 39 篇并发上传
        # 时出现 QueuePool 超时导致索引失败）。
        if index_modes is None:
            index_modes = resolve_index_modes(kb_id)
        want_vectors = "rag" in index_modes
        want_wiki = "wiki" in index_modes

        cfg = indexing_config or {}
        parent_size = cfg.get("parent_chunk_size", 1024)
        child_size = cfg.get("child_chunk_size", 128)
        overlap = cfg.get("overlap_tokens", 20)
        parent_child = cfg.get("parent_child_indexing", True)
        auto_keywords = cfg.get("auto_keywords_count", 0)
        auto_questions = cfg.get("auto_questions_count", 0)
        separators = cfg.get("separators") or None
        child_separators = cfg.get("child_separators") or None

        logger.info(
            "Indexing config for document %s: parent_size=%d, child_size=%d, overlap=%d, "
            "parent_child=%s, auto_keywords=%d, auto_questions=%d, parent_seps=%s, child_seps=%s",
            document_id, parent_size, child_size, overlap, parent_child, auto_keywords,
            auto_questions, bool(separators), bool(child_separators),
        )

        _embed_fn = embed_batch if chunk_method == "embedding_semantic" else None
        # 多模态：``rag`` 模式下才抽图——仅 Wiki 的库不做检索，多花一次重解析没有收益。
        _want_assets = want_vectors and multimodal_indexing_enabled(cfg)
        parent_chunks, raw_assets = parse_and_chunk_rich(
            file_bytes, mime_type, chunk_method=chunk_method,
            parent_size=parent_size, child_size=child_size, overlap=overlap,
            embed_fn=_embed_fn, separators=separators, child_separators=child_separators,
            with_assets=_want_assets,
        )
        logger.info("Parsed %d parent chunks for document %s", len(parent_chunks), document_id)

        if not parent_chunks:
            # 解析不出任何内容（空文件、纯图片 PDF、不认识的格式…）也必须落终态：
            # 直接 return 会让文档永远停在「索引中」，前端一直转圈且无从重试。
            logger.warning("No chunks produced for document %s", document_id)
            update_document_status(
                document_id, "failed", error="未能从该文件解析出任何文本内容，请确认文件格式与内容"
            )
            return

        # 资产必须在向量化之前落库：它会把父块正文里的图片占位符改写成真实资产 URL，
        # 而入库的分块正文与被向量化的文本必须是同一份。
        stored_asset_ids = persist_document_assets(
            kb_id=kb_id,
            document_id=document_id,
            user_id=user_id,
            assets=raw_assets,
            parents=parent_chunks,
        )

        dense_vecs: list = []
        if want_vectors:
            get_or_create_collection()
            if parent_child:
                embed_texts = [child.content for pc in parent_chunks for child in pc.children]
            else:
                embed_texts = [pc.content for pc in parent_chunks]
            dense_vecs = embed_batch(embed_texts)
        else:
            # 仅 Wiki 模式：分块照写，跳过向量化与 Milvus 写入
            logger.info(
                "Document %s: kb %s 未启用向量检索，跳过向量化（index_modes=%s）",
                document_id, kb_id, index_modes,
            )

        milvus_rows: list[dict] = []
        # (parent_chunk_id, chunk_index, questions) — embedded and written for the
        # whole document at once instead of one Milvus round trip set per chunk.
        question_entries: list[tuple[str, int, list[str]]] = []
        vec_idx = 0

        db = SessionLocal()
        try:
            for pc_idx, pc in enumerate(parent_chunks):
                chunk_tags: list[str] = []
                if auto_keywords > 0:
                    chunk_tags = enrichment.extract_keywords_llm(pc.content, auto_keywords)

                chunk_questions: list[str] = []
                if auto_questions > 0:
                    chunk_questions = enrichment.generate_questions_llm(pc.content, auto_questions)

                db_chunk = KBChunk(
                    chunk_id=pc.parent_id,
                    kb_id=kb_id,
                    document_id=document_id,
                    chunk_index=pc_idx,
                    content=pc.content,
                    tags=chunk_tags,
                    questions=chunk_questions,
                    char_start=pc.char_start,
                    char_end=pc.char_end,
                )
                db.add(db_chunk)

                if not want_vectors:
                    continue

                if chunk_questions:
                    question_entries.append((pc.parent_id, pc_idx, chunk_questions))

                if parent_child:
                    for child in pc.children:
                        tags_for_bm25 = chunk_tags if chunk_tags else []
                        sparse_text = build_sparse_text(child.content, tags_for_bm25)
                        milvus_rows.append({
                            "chunk_id":        child.child_id,
                            "parent_chunk_id": pc.parent_id,
                            "row_type":        "chunk",
                            "user_id":         user_id,
                            "kb_id":           kb_id,
                            "document_id":     document_id,
                            "title":           truncate_utf8(title, TITLE_FIELD_MAX_BYTES),
                            "content":         truncate_utf8(child.content),
                            "tags_text":       truncate_utf8(" ".join(tags_for_bm25), TAGS_FIELD_MAX_BYTES),
                            "chunk_index":     child.index,
                            "dense_embedding": dense_vecs[vec_idx],
                            "sparse_text":     sparse_text,
                        })
                        vec_idx += 1
                else:
                    tags_for_bm25 = chunk_tags if chunk_tags else []
                    sparse_text = build_sparse_text(pc.content, tags_for_bm25)
                    milvus_rows.append({
                        "chunk_id":        pc.parent_id,
                        "parent_chunk_id": pc.parent_id,
                        "row_type":        "chunk",
                        "user_id":         user_id,
                        "kb_id":           kb_id,
                        "document_id":     document_id,
                        "title":           truncate_utf8(title, TITLE_FIELD_MAX_BYTES),
                        "content":         truncate_utf8(pc.content),
                        "tags_text":       truncate_utf8(" ".join(tags_for_bm25), TAGS_FIELD_MAX_BYTES),
                        "chunk_index":     pc_idx,
                        "dense_embedding": dense_vecs[vec_idx],
                        "sparse_text":     sparse_text,
                    })
                    vec_idx += 1

            db.commit()
            logger.info("Saved %d KBChunk records for document %s", len(parent_chunks), document_id)
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        if want_vectors:
            # Rows left by an earlier failed attempt carry other (random) chunk ids;
            # clear them so the fresh ids below can be plain inserts.
            delete_document_vectors(document_id, kb_id)
            insert_rows(milvus_rows)
            logger.info("Inserted %d chunk vectors to Milvus for document %s", len(milvus_rows), document_id)

        if question_entries:
            try:
                flat_questions = [q for _, _, qs in question_entries for q in qs]
                question_vecs = embed_batch(flat_questions)
                vec_iter = iter(question_vecs)
                question_rows: list[dict] = []
                for parent_id, chunk_index, qs in question_entries:
                    question_rows.extend(build_question_rows(
                        parent_id, qs, [next(vec_iter) for _ in qs],
                        user_id=user_id, kb_id=kb_id, document_id=document_id,
                        title=title, chunk_index=chunk_index,
                    ))
                insert_rows(question_rows)
                logger.info("Inserted %d question rows for document %s", len(question_rows), document_id)
            except Exception as q_exc:
                # Questions only add recall; the document stays searchable by its chunks.
                logger.warning("Question rows failed for document %s: %s", document_id, q_exc)

        # 图生文 + 资产检索行。放在文本索引之后：VLM 调用慢且可能没配，文本检索不该等它。
        if stored_asset_ids and want_vectors:
            index_document_assets(
                loop=loop,
                asset_ids=stored_asset_ids,
                kb_id=kb_id,
                document_id=document_id,
                user_id=user_id,
                title=title,
            )

        update_document_status(document_id, "completed")
        logger.info("Indexing completed for document %s", document_id)

        if want_wiki:
            enqueue_wiki_ingest(kb_id, document_id)

    except Exception as exc:
        logger.error("Background vectorisation failed for document %s: %s", document_id, exc, exc_info=True)
        from features.knowledge.vector_client import VectorStoreUnavailableError

        error = str(exc) if isinstance(exc, VectorStoreUnavailableError) else f"{type(exc).__name__}: {exc}"
        update_document_status(document_id, "failed", error=error)


def persist_document_assets(
    *,
    kb_id: str,
    document_id: str,
    user_id: str,
    assets: list,
    parents: list,
) -> list[str]:
    """落盘文档抽出的媒体资产，返回其 id。失败只记日志——正文索引不能被一张图拖垮。

    只回 id 不回 ORM 行：session 一关行就 detach，后续任何属性访问都可能炸在
    「已过期属性重新加载」上。下游本来也只需要 id 去开新 session 重查。
    """
    if not assets:
        return []
    try:
        from core.db.engine import SessionLocal
        from features.knowledge.kb_assets import persist_assets

        with SessionLocal() as db:
            created = persist_assets(
                db,
                kb_id=kb_id,
                document_id=document_id,
                user_id=user_id,
                assets=assets,
                parents=parents,
            )
            return [row.asset_id for row in created]
    except Exception as exc:
        logger.warning("文档 %s 资产落盘失败，仅索引正文: %s", document_id, exc)
        return []


def index_document_assets(
    *,
    loop,
    asset_ids: list,
    kb_id: str,
    document_id: str,
    user_id: str,
    title: str,
) -> None:
    """给资产生成描述并写入检索行。整段失败不影响已完成的正文索引。"""
    if not asset_ids:
        return
    try:
        from core.db.engine import SessionLocal
        from features.knowledge.models import KBAsset
        from features.knowledge.asset_captions import generate_captions
        from features.knowledge.asset_indexing import index_assets, mark_vector_state

        with SessionLocal() as db:
            rows = db.query(KBAsset).filter(KBAsset.asset_id.in_(asset_ids)).all()
            if not rows:
                return
            generate_captions(db, rows, loop=loop)
            written = index_assets(
                rows, user_id=user_id, kb_id=kb_id, document_id=document_id, title=title
            )
            if written:
                mark_vector_state(db, rows, "text", "ok")
    except Exception as exc:
        logger.warning("文档 %s 资产索引失败，图片不可检索: %s", document_id, exc)


def resolve_index_modes(kb_id: str) -> list[str]:
    """读该知识库的索引模式。查不到按仅 RAG 处理——历史库都是这个语义。"""
    try:
        from core.db.engine import SessionLocal
        from features.knowledge.wiki.config import index_modes_for_kb

        with SessionLocal() as db:
            return index_modes_for_kb(db, kb_id)
    except Exception as exc:
        logger.warning("解析知识库 %s 的索引模式失败，按仅 RAG 处理: %s", kb_id, exc)
        return ["rag"]


def enqueue_wiki_ingest(kb_id: str, document_id: str) -> None:
    """索引完成后把文档排进 Wiki 生成队列。

    入队失败不能反过来把文档判成索引失败——分块和向量都已经写好了，检索本身是
    可用的，Wiki 缺了可以之后用重新生成接口补。
    """
    try:
        from core.db.engine import SessionLocal
        from features.knowledge.wiki.jobs import enqueue_ingest

        with SessionLocal() as db:
            enqueue_ingest(db, kb_id, [document_id])
    except Exception as exc:
        logger.warning("文档 %s 排入 Wiki 生成队列失败: %s", document_id, exc)

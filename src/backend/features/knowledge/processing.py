"""Index one document: parse → chunks → model enrichment → database rows → vectors → assets."""
from __future__ import annotations
import logging
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

import requests
from core.foundation.db import engine as db_engine
from core.foundation.infra.exceptions import StorageError
from core.models.retrieval import embedding
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from features.knowledge import enrichment, index_queue, kb_assets, kb_parser, kb_vector, vector_client, vector_indexing
from features.knowledge.constants import ASSET_ROW_PREFIX, TAGS_FIELD_MAX_BYTES, TITLE_FIELD_MAX_BYTES
from features.knowledge.models import KBChunk
from features.knowledge.parser_types import ParentChunk
from features.knowledge.vector_fields import truncate_utf8

logger = logging.getLogger(__name__)

def is_transient(exc: BaseException) -> bool:
    """失败的根源是网络或外部服务一时不可用，隔一会儿重试有意义。"""
    seen: Optional[BaseException] = exc
    while seen is not None:
        if isinstance(seen, requests.HTTPError) and seen.response is not None:
            return seen.response.status_code in (408, 429) or seen.response.status_code >= 500
        if isinstance(seen, (
            requests.RequestException, ConnectionError, TimeoutError, StorageError,
            vector_client.VectorStoreUnavailableError, OperationalError, PoolTimeoutError,
        )) or type(seen).__module__.split(".")[0] in ("pymilvus", "grpc"):
            return True
        seen = seen.__cause__ or seen.__context__
    return False

def describe_failure(exc: BaseException) -> str:
    """写进文档、直接给上传者看的失败原因。"""
    if isinstance(exc, (vector_client.VectorStoreUnavailableError, EmptyDocumentError)):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"

class EmptyDocumentError(ValueError):
    """解析不出任何内容（空文件、纯图片 PDF、不认识的格式…）。"""

    def __init__(self) -> None:
        super().__init__("未能从该文件解析出任何文本内容，请确认文件格式与内容")

@dataclass(frozen=True)
class _Options:
    """The knowledge space's indexing config with every default in one place."""
    parent_size: int
    child_size: int
    overlap: int
    parent_child: bool
    keywords: int
    questions: int
    separators: Optional[list[str]]
    child_separators: Optional[list[str]]
    multimodal: bool

    @classmethod
    def from_config(cls, cfg: dict) -> "_Options":
        return cls(
            parent_size=cfg.get("parent_chunk_size", 1024),
            child_size=cfg.get("child_chunk_size", 128),
            overlap=cfg.get("overlap_tokens", 20),
            parent_child=cfg.get("parent_child_indexing", True),
            keywords=cfg.get("auto_keywords_count", 0),
            questions=cfg.get("auto_questions_count", 0),
            separators=cfg.get("separators") or None,
            child_separators=cfg.get("child_separators") or None,
            multimodal=kb_assets.multimodal_indexing_enabled(cfg),
        )

@dataclass
class _DocumentIndex:
    """One indexing run: whose document it is, and what the stages have produced so far."""
    document_id: str
    claim: str
    kb_id: str
    user_id: str
    title: str
    options: _Options
    parents: list[ParentChunk] = field(default_factory=list)
    tags: list[list[str]] = field(default_factory=list)
    questions: list[list[str]] = field(default_factory=list)

    @property
    def owner(self) -> dict[str, str]:
        return {"user_id": self.user_id, "kb_id": self.kb_id, "document_id": self.document_id}

    def pieces(self, position: int) -> list[tuple[str, str, int]]:
        """``(chunk id, text, index)`` of what gets embedded for the parent at ``position``."""
        parent = self.parents[position]
        if self.options.parent_child:
            return [(child.child_id, child.content, child.index) for child in parent.children]
        return [(parent.parent_id, parent.content, position)]

    def embed_pieces(self) -> list[list[float]]:
        """One vector per piece, in document order."""
        vector_client.get_or_create_collection()
        return embedding.embed_batch(
            [text for position in range(len(self.parents)) for _, text, _ in self.pieces(position)]
        )

    def enrich(self) -> None:
        self.tags, self.questions = enrichment.enrich_chunks(
            [parent.content for parent in self.parents],
            keywords=self.options.keywords, questions=self.options.questions,
        )

    def save_chunks(self) -> None:
        """整篇换掉该文档的分块：重跑、重新索引都不会留下两份。"""
        with db_engine.SessionLocal() as db:
            index_queue.lock_claimed(db, self.document_id, self.claim)
            db.query(KBChunk).filter(KBChunk.document_id == self.document_id).delete(synchronize_session=False)
            db.add_all(
                KBChunk(
                    chunk_id=parent.parent_id,
                    kb_id=self.kb_id,
                    document_id=self.document_id,
                    chunk_index=position,
                    content=parent.content,
                    tags=tags,
                    questions=questions,
                    char_start=parent.char_start,
                    char_end=parent.char_end,
                )
                for position, (parent, tags, questions) in enumerate(zip(self.parents, self.tags, self.questions))
            )
            db.commit()
        logger.info("Saved %d KBChunk records for document %s", len(self.parents), self.document_id)

    def require_claim(self) -> None:
        with db_engine.SessionLocal() as db:
            index_queue.lock_claimed(db, self.document_id, self.claim)
            db.rollback()

    @contextmanager
    def writing_vectors(self, row_ids: list[str]) -> Iterator[None]:
        """向量库不在数据库事务里：写之前核对持有权，写完再核对一次，已经失去就撤回刚写的行。"""
        self.require_claim()
        yield
        try:
            self.require_claim()
        except index_queue.IndexClaimLost:
            vector_indexing.delete_rows(row_ids, self.kb_id)
            raise

    def write_chunk_vectors(self, vectors: list[list[float]]) -> None:
        next_vector = iter(vectors)
        title = truncate_utf8(self.title, TITLE_FIELD_MAX_BYTES)
        rows: list[dict[str, Any]] = [
            {
                "chunk_id": chunk_id,
                "parent_chunk_id": parent.parent_id,
                "row_type": "chunk",
                **self.owner,
                "title": title,
                "content": truncate_utf8(content),
                "tags_text": truncate_utf8(" ".join(tags), TAGS_FIELD_MAX_BYTES),
                "chunk_index": index,
                "dense_embedding": next(next_vector),
                "sparse_text": kb_vector.build_sparse_text(content, tags),
            }
            for position, (parent, tags) in enumerate(zip(self.parents, self.tags))
            for chunk_id, content, index in self.pieces(position)
        ]
        # Rows left by an earlier failed attempt carry other (random) chunk ids;
        # clear them so the fresh ids below can be plain inserts.
        with self.writing_vectors([row["chunk_id"] for row in rows]):
            vector_indexing.delete_document_vectors(self.document_id, self.kb_id)
            vector_indexing.insert_rows(rows)
        logger.info("Inserted %d chunk vectors to Milvus for document %s", len(rows), self.document_id)

    def write_question_vectors(self) -> None:
        """Embed and write every question of the document at once, not per chunk."""
        if not any(self.questions):
            return
        try:
            vectors = iter(embedding.embed_batch([q for questions in self.questions for q in questions]))
            rows: list[dict[str, Any]] = []
            for position, (parent, questions) in enumerate(zip(self.parents, self.questions)):
                rows.extend(vector_indexing.build_question_rows(
                    parent.parent_id, questions, [next(vectors) for _ in questions],
                    **self.owner, title=self.title, chunk_index=position,
                ))
            with self.writing_vectors([row["chunk_id"] for row in rows]):
                vector_indexing.insert_rows(rows)
            logger.info("Inserted %d question rows for document %s", len(rows), self.document_id)
        except index_queue.IndexClaimLost:
            raise
        except Exception as q_exc:
            # Questions only add recall; the document stays searchable by its chunks.
            logger.warning("Question rows failed for document %s: %s", self.document_id, q_exc)

def vectorise_document_background(
    document_id: str,
    claim: str,
    kb_id: str,
    user_id: str,
    title: str,
    file_bytes: bytes,
    mime_type: str,
    chunk_method: str,
    indexing_config: Optional[dict] = None,
    index_modes: Optional[list[str]] = None,
    loop=None,
) -> None:
    """Run every indexing stage and mark the document completed; a failure is raised for the worker to settle."""
    # 调用方手上都有 KBSpace，能传就传：批量上传时每篇再开一次 session 去
    # 重读同一行，会和并发的索引任务一起把连接池顶满（实测 39 篇并发上传
    # 时出现 QueuePool 超时导致索引失败）。
    if index_modes is None:
        index_modes = resolve_index_modes(kb_id)
    want_vectors = "rag" in index_modes
    options = _Options.from_config(indexing_config or {})
    logger.info(
        "Indexing config for document %s: parent_size=%d, child_size=%d, overlap=%d, "
        "parent_child=%s, auto_keywords=%d, auto_questions=%d, parent_seps=%s, child_seps=%s",
        document_id, options.parent_size, options.child_size, options.overlap, options.parent_child,
        options.keywords, options.questions, bool(options.separators), bool(options.child_separators),
    )
    index = _DocumentIndex(document_id, claim, kb_id, user_id, title, options)
    index.parents, raw_assets = kb_parser.parse_and_chunk_rich(
        file_bytes, mime_type, chunk_method=chunk_method,
        parent_size=options.parent_size, child_size=options.child_size, overlap=options.overlap,
        embed_fn=embedding.embed_batch if chunk_method == "embedding_semantic" else None,
        separators=options.separators, child_separators=options.child_separators,
        # 多模态：``rag`` 模式下才抽图——仅 Wiki 的库不做检索，多花一次重解析没有收益。
        with_assets=want_vectors and options.multimodal,
    )
    logger.info("Parsed %d parent chunks for document %s", len(index.parents), document_id)
    if not index.parents:
        # 也必须落终态：悄悄返回会让文档永远停在「索引中」，前端一直转圈且无从重试。
        raise EmptyDocumentError()
    # 资产必须在向量化之前落库：它会把父块正文里的图片占位符改写成真实资产 URL，
    # 而入库的分块正文与被向量化的文本必须是同一份。
    stored_asset_ids = persist_document_assets(
        kb_id=kb_id, document_id=document_id, claim=claim, user_id=user_id, assets=raw_assets, parents=index.parents,
    )
    if want_vectors:
        vectors = index.embed_pieces()
    else:
        # 仅 Wiki 模式：分块照写，跳过向量化与 Milvus 写入
        logger.info("Document %s: kb %s 未启用向量检索，跳过向量化（index_modes=%s）", document_id, kb_id, index_modes,)
    index.enrich()
    index.save_chunks()
    if want_vectors:
        index.write_chunk_vectors(vectors)
        index.write_question_vectors()
        # 图生文 + 资产检索行。放在文本索引之后：VLM 调用慢且可能没配，文本检索不该等它。
        index_document_assets(
            index, loop=loop, asset_ids=stored_asset_ids,
        )
    with db_engine.SessionLocal() as db:
        index_queue.complete(db, document_id, claim)
    logger.info("Indexing completed for document %s", document_id)
    if "wiki" in index_modes:
        enqueue_wiki_ingest(kb_id, document_id)

def persist_document_assets(*, kb_id: str, document_id: str, claim: str, user_id: str, assets: list, parents: list) -> list[str]:
    """用这次抽出的媒体资产换掉文档原有的，返回其 id。失败只记日志——正文索引不能被一张图拖垮。"""
    try:
        with db_engine.SessionLocal() as db:
            created = kb_assets.persist_assets(
                db,
                kb_id=kb_id,
                document_id=document_id,
                claim=claim,
                user_id=user_id,
                assets=assets,
                parents=parents,
            )
            return [row.asset_id for row in created]
    except index_queue.IndexClaimLost:
        raise
    except Exception as exc:
        logger.warning("文档 %s 资产落盘失败，仅索引正文: %s", document_id, exc)
        return []

def index_document_assets(index: _DocumentIndex, *, loop, asset_ids: list) -> None:
    """给资产生成描述并写入检索行。整段失败不影响已完成的正文索引。"""
    if not asset_ids:
        return
    try:
        from features.knowledge.models import KBAsset
        from features.knowledge.asset_captions import generate_captions
        from features.knowledge.asset_indexing import index_assets, mark_vector_state
        with db_engine.SessionLocal() as db:
            rows = db.query(KBAsset).filter(KBAsset.asset_id.in_(asset_ids)).all()
            if not rows:
                return
            # 看图可能要几分钟：先结束这次读，别让整段模型调用占着一条数据库连接
            db.expire_on_commit = False
            db.commit()
            generate_captions(db, rows, loop=loop)
            with index.writing_vectors([f"{ASSET_ROW_PREFIX}{row.asset_id}" for row in rows]):
                written = index_assets(rows, **index.owner, title=index.title)
            if written:
                mark_vector_state(db, rows, "text", "ok")
    except index_queue.IndexClaimLost:
        raise
    except Exception as exc:
        logger.warning("文档 %s 资产索引失败，图片不可检索: %s", index.document_id, exc)

def resolve_index_modes(kb_id: str) -> list[str]:
    """读该知识库的索引模式。查不到按仅 RAG 处理——历史库都是这个语义。"""
    try:
        from features.knowledge.wiki.config import index_modes_for_kb
        with db_engine.SessionLocal() as db:
            return index_modes_for_kb(db, kb_id)
    except Exception as exc:
        logger.warning("解析知识库 %s 的索引模式失败，按仅 RAG 处理: %s", kb_id, exc)
        return ["rag"]

def enqueue_wiki_ingest(kb_id: str, document_id: str) -> None:
    """索引完成后把文档排进 Wiki 生成队列。"""
    try:
        from features.knowledge.wiki.jobs import enqueue_ingest
        with db_engine.SessionLocal() as db:
            enqueue_ingest(db, kb_id, [document_id])
    except Exception as exc:
        logger.warning("文档 %s 排入 Wiki 生成队列失败: %s", document_id, exc)

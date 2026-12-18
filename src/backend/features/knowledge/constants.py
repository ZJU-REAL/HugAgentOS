"""Constants shared across the knowledge-base feature: vocabularies, vector limits, parser tables."""

from __future__ import annotations


# ── Vocabularies ────────────────────────────────────────────────────────────

# Vector row type of image assets. Used by asset_indexing.py, vector_maintenance.py.
ROW_TYPE_IMAGE = "image"

# Vector row id prefix of asset rows.
# Used by asset_indexing.py, kb_assets.py, vector_maintenance.py.
ASSET_ROW_PREFIX = "a_"

# Upload MIME type -> file suffix used by the parser. Used by parser_extract.py.
MIME_TO_SUFFIX: dict[str, str] = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/msword": ".doc",
    "application/wps-office.wps": ".wps",
    "application/wps-office.et": ".et",
    "application/wps-office.dps": ".dps",
    "text/plain": ".txt",
    "text/markdown": ".txt",
    "text/x-markdown": ".txt",
    "text/csv": ".csv",
    "application/json": ".txt",
}

# Split points of recursive chunking, coarse to fine. Used by parser_chunks.py, parser_semantic.py.
RECURSIVE_SEPARATORS = ["\n\n", "\n", "。", ".", "；", ";", "，", ",", " "]

# Used by kb_vector_state.py, vector_client.py, vector_maintenance.py.
# Pre-HNSW collection: IVF_FLAT, no partition key. Still used on Milvus Lite and on
# servers that have not run ``python -m features.knowledge.vector_maintenance migrate``.
LEGACY_COLLECTION_NAME = "hugagent_kb_private"

# Used by vector_client.py, vector_maintenance.py.
# Current server collection: HNSW dense index, ``kb_id`` as partition key.
CURRENT_COLLECTION_NAME = "hugagent_kb_private_v2"

# Wiki page type: document summary (persisted).
# Used by models.py, wiki/finalize.py, wiki/local_provider.py.
WIKI_PAGE_TYPE_SUMMARY = "summary"

# Wiki page type: entity (persisted). Used by wiki/store.py.
WIKI_PAGE_TYPE_ENTITY = "entity"

# Wiki page type: concept (persisted); read through WIKI_KNOWLEDGE_PAGE_TYPES / _LABELS.
WIKI_PAGE_TYPE_CONCEPT = "concept"

# Wiki page type: index (persisted).
# Used by wiki/finalize.py, wiki/local_graph.py, wiki/local_provider.py.
WIKI_PAGE_TYPE_INDEX = "index"

# Wiki page type: synthesis (persisted); read through WIKI_KNOWLEDGE_PAGE_TYPES / _LABELS.
WIKI_PAGE_TYPE_SYNTHESIS = "synthesis"

# Wiki page type: comparison (persisted); read through WIKI_KNOWLEDGE_PAGE_TYPES / _LABELS.
WIKI_PAGE_TYPE_COMPARISON = "comparison"

# Wiki page types that hold extracted knowledge. Used by wiki/finalize.py, wiki/local_provider.py.
WIKI_KNOWLEDGE_PAGE_TYPES = (
    WIKI_PAGE_TYPE_ENTITY,
    WIKI_PAGE_TYPE_CONCEPT,
    WIKI_PAGE_TYPE_SYNTHESIS,
    WIKI_PAGE_TYPE_COMPARISON,
)

# Wiki page type -> display label.
# Used by wiki/finalize.py, wiki/local_projection.py, wiki/local_provider.py.
WIKI_PAGE_TYPE_LABELS = {
    WIKI_PAGE_TYPE_CONCEPT: "概念",
    WIKI_PAGE_TYPE_ENTITY: "实体",
    WIKI_PAGE_TYPE_SYNTHESIS: "综述",
    WIKI_PAGE_TYPE_COMPARISON: "对比",
    WIKI_PAGE_TYPE_SUMMARY: "文档摘要",
    WIKI_PAGE_TYPE_INDEX: "总索引",
}

# Wiki page edit source written by the generation pipeline (persisted).
# Used by models.py, wiki/store.py.
WIKI_EDIT_SOURCE_PIPELINE = "pipeline"

# Used by edition_ee/routes/admin_kb.py, service.py.
# Fixed owner for admin-managed public knowledge bases. Public KB spaces are owned
# by this synthetic system account so that admin endpoints can reuse the ownership-
# scoped KBService methods (upload/delete/update) by passing this user_id.
SYSTEM_KB_OWNER_ID = "system_public_kb"

# KB index mode: vector retrieval (persisted in kb_spaces.metadata). Used by wiki/config.py.
INDEX_MODE_RAG = "rag"

# KB index mode: wiki graph (persisted in kb_spaces.metadata).
# Used by wiki/config.py, wiki_router.py.
INDEX_MODE_WIKI = "wiki"

# All KB index modes. Used by wiki/config.py.
VALID_INDEX_MODES = (INDEX_MODE_RAG, INDEX_MODE_WIKI)

# Slug of the wiki index page. Used by wiki/finalize.py, wiki/local_provider.py.
INDEX_SLUG = "index/main"

# Wiki job kind: ingest a document (persisted). Used by wiki/jobs.py.
JOB_INGEST = "ingest"

# Wiki job kind: retract a document (persisted). Used by wiki/jobs.py, wiki/worker.py.
JOB_RETRACT = "retract"

# Wiki job kind: rebuild the index (persisted). Used by wiki/jobs.py, wiki/worker.py.
JOB_FINALIZE = "finalize"


# ── Limits and timeouts ─────────────────────────────────────────────────────

# Used by edition_ee/routes/admin_kb.py, api/kb_documents.py.
# Shared (team / public) KB documents. Private KBs have no fixed cap: they follow the
# configured personal_kb_upload_limit_mb (role / team / user permissions).
MAX_FILE_SIZE = 200 * 1024 * 1024  # 200MB

# Largest asset returned for preview (bytes).
# Used by edition_ee/routes/admin_kb.py, api/kb_assets.py.
MAX_PREVIEW_SIZE = 20 * 1024 * 1024  # 20MB

# Milvus title field size (bytes).
# Used by asset_indexing.py, processing.py, vector_client.py +1 more.
TITLE_FIELD_MAX_BYTES = 500

# Milvus content field size (bytes). Used by vector_client.py, vector_fields.py.
CONTENT_FIELD_MAX_BYTES = 4096

# Milvus tags field size (bytes).
# Used by asset_indexing.py, processing.py, vector_client.py +1 more.
TAGS_FIELD_MAX_BYTES = 1000

# Maximum wiki category path depth. Used by wiki/store.py.
WIKI_CATEGORY_MAX_DEPTH = 3

# Used by api/kb_wiki.py, wiki/local_graph.py.
# 概念图谱单次返回的节点上限。这是前端渲染性能的闸，路由与实现层取同一个值。
MAX_GRAPH_NODES = 300

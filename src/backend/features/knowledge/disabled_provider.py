"""Community edition has no externally managed knowledge provider."""

def is_enabled() -> bool:
    return False

def get_provider_name() -> str:
    return ""

def get_provider_cache_identity(provider_name: str | None = None) -> str:
    return f"{provider_name or 'ce'}:disabled"

class CollectionDirectoryUnavailable(RuntimeError):
    pass

def collection_snapshot() -> list:
    return []

def get_collections(*args, **kwargs) -> list:
    return []

async def get_collections_async(*args, **kwargs) -> list:
    return []

def warm_collections() -> None:
    return None

def list_documents(*args, **kwargs) -> list:
    return []

def get_document_detail(*args, **kwargs):
    return None

def open_original_document(*args, **kwargs):
    return None

def list_document_chunks(dataset_id: str, document_id: str, *, page: int = 1, page_size: int = 20) -> dict:
    from core.foundation.infra.exceptions import ResourceNotFoundError
    raise ResourceNotFoundError(resource_type="kb_document", resource_id=document_id)

def get_allowed_collection_ids(*args, **kwargs):
    return None

def runtime_request_context(enabled_kb_ids: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    return {}, {}

def supports_wiki() -> bool:
    """社区版没有外接知识后端，因此这一路不提供 Wiki。"""
    return False

def wiki_module():
    return None

__all__ = [
    "CollectionDirectoryUnavailable",
    "collection_snapshot",
    "get_allowed_collection_ids",
    "get_collections",
    "get_collections_async",
    "get_document_detail",
    "open_original_document",
    "list_document_chunks",
    "get_provider_cache_identity",
    "get_provider_name",
    "is_enabled",
    "list_documents",
    "runtime_request_context",
    "supports_wiki",
    "warm_collections",
    "wiki_module",
]

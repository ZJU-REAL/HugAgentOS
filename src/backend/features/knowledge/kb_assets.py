from __future__ import annotations
import os
import uuid
from typing import Iterable, Optional, Sequence
from features.knowledge.parser_types import RawAsset
from features.knowledge.parser_extract import image_extension_for_mime
import logging
from core.foundation.config.environment import deployment_environment
logger = logging.getLogger(__name__)
from features.knowledge.constants import ASSET_ROW_PREFIX

MIN_ASSET_EDGE_PX = int(os.getenv("KB_ASSET_MIN_EDGE_PX", "64"))

MIN_ASSET_BYTES = int(os.getenv("KB_ASSET_MIN_BYTES", "4096"))

def multimodal_indexing_enabled(indexing_config: Optional[dict]) -> bool:
    """Whether to extract and index media for this document."""
    if isinstance(indexing_config, dict) and indexing_config.get("multimodal_indexing") is not None:
        return bool(indexing_config.get("multimodal_indexing"))
    return (os.getenv("KB_MULTIMODAL_INDEXING", "true") or "").strip().lower() not in ("false", "0", "no",)

def asset_public_url(asset_id: str) -> str:
    """Frontend-resolvable URL for an asset. Matches the route in ``api/kb_assets.py``."""
    prefix = (os.getenv("KB_ASSET_URL_PREFIX", "/api") or "").rstrip("/")
    return f"{prefix}/v1/catalog/kb/assets/{asset_id}"

def is_worth_indexing(asset: RawAsset) -> bool:
    """Filter out layout noise (rules, bullets, logos) before it costs a vision call."""
    if len(asset.data) < MIN_ASSET_BYTES:
        return False
    try:
        import io
        from PIL import Image  # optional dependency (transitive via python-pptx)
        with Image.open(io.BytesIO(asset.data)) as im:
            width, height = im.size
        if min(width, height) < MIN_ASSET_EDGE_PX:
            return False
    except Exception:
        # Pillow missing or the bytes are not a decodable image — the byte-size floor
        # above is the fallback filter; never drop an asset because probing failed.
        pass
    return True

def locate_parent_chunk(parents: Sequence, placeholder: str) -> Optional[object]:
    """Find the parent chunk whose text references this asset."""
    return next((p for p in parents if placeholder and placeholder in (p.content or "")), None)

def rewrite_placeholder(parents: Sequence, placeholder: str, url: str) -> None:
    """Point the markdown image link at the stored asset."""
    needle = f"]({placeholder})"
    replacement = f"]({url})"
    for parent in parents:
        if needle in (parent.content or ""):
            parent.content = parent.content.replace(needle, replacement)
        for child in getattr(parent, "children", []) or []:
            if needle in (child.content or ""):
                child.content = child.content.replace(needle, replacement)

def persist_assets(
    db,
    *,
    kb_id: str,
    document_id: str,
    claim: str,
    user_id: str,
    assets: Sequence[RawAsset],
    parents: Sequence,
) -> list:
    """Store asset bytes, replace the document's ``kb_assets`` rows, and link them to parent chunks."""
    from features.knowledge import index_queue
    from features.knowledge.models import KBAsset
    from core.workspace.files.storage import generate_storage_key, get_storage
    env = deployment_environment()
    created: list = []
    urls: list[tuple[str, str]] = []
    for asset in assets:
        if not is_worth_indexing(asset):
            continue
        asset_id = uuid.uuid4().hex[:32]
        suffix = image_extension_for_mime(asset.mime_type) if asset.kind == "image" else ".bin"
        storage_key = generate_storage_key(
            env=env,
            user_id=user_id,
            category="kb_assets",
            filename=f"{asset_id}{suffix}",
        )
        try:
            get_storage().upload_bytes(asset.data, storage_key)
        except Exception as exc:
            logger.warning("资产 %s 落盘失败，跳过: %s", asset.placeholder, exc)
            continue
        parent = locate_parent_chunk(parents, asset.placeholder)
        created.append(KBAsset(
            asset_id=asset_id,
            kb_id=kb_id,
            document_id=document_id,
            chunk_id=getattr(parent, "parent_id", None),
            kind=asset.kind,
            mime_type=asset.mime_type,
            storage_key=storage_key,
            size_bytes=len(asset.data),
            asset_index=asset.index,
            locator=asset.locator or {},
            text_content=asset.text_content or "",
            caption_status="pending",
            vector_state={},
            extra_data={"placeholder": asset.placeholder},
        ))
        urls.append((asset.placeholder, asset_public_url(asset_id)))
    uploaded = [row.storage_key for row in created]
    try:
        index_queue.lock_claimed(db, document_id, claim)
        replaced = drop_document_assets(db, document_id)
        db.add_all(created)
        db.commit()
    except Exception:
        db.rollback()
        delete_stored_files(uploaded)
        raise
    delete_stored_files(replaced)
    for placeholder, url in urls:
        rewrite_placeholder(parents, placeholder, url)
    if created:
        logger.info("文档 %s 抽出并落盘 %d 个资产", document_id, len(created))
    return created

def drop_document_assets(db, document_id: str) -> list[str]:
    """Delete a document's asset rows in the caller's transaction.

    Returns their storage keys, for :func:`delete_stored_files` once that transaction has committed.
    """
    from features.knowledge.models import KBAsset
    of_document = db.query(KBAsset).filter(KBAsset.document_id == document_id)
    keys = [key for (key,) in of_document.with_entities(KBAsset.storage_key)]
    of_document.delete(synchronize_session=False)
    return keys

def delete_stored_files(storage_keys: Iterable[str]) -> None:
    """Best-effort removal of stored objects whose rows are already gone."""
    keys = list(storage_keys)
    if not keys:
        return
    from core.workspace.files.storage import get_storage
    for key in keys:
        try:
            get_storage().delete(key)
        except Exception as exc:
            logger.warning("知识库文件 %s 清理失败: %s", key, exc)

def fetch_assets_for_chunks(chunk_ids: Iterable[str], *, max_per_chunk: int = 4) -> dict:
    """Map parent-chunk id → its assets, for attaching to retrieval results."""
    ids = [c for c in dict.fromkeys(chunk_ids) if c]
    if not ids:
        return {}
    direct = [c for c in ids if not c.startswith(ASSET_ROW_PREFIX)]
    orphan_asset_ids = [c[len(ASSET_ROW_PREFIX) :] for c in ids if c.startswith(ASSET_ROW_PREFIX)]
    try:
        from core.foundation.db.engine import SessionLocal
        from features.knowledge.models import KBAsset
        from sqlalchemy import or_
        with SessionLocal() as db:
            clauses = []
            if direct:
                clauses.append(KBAsset.chunk_id.in_(direct))
            if orphan_asset_ids:
                clauses.append(KBAsset.asset_id.in_(orphan_asset_ids))
            if not clauses:
                return {}
            rows = db.query(KBAsset).filter(or_(*clauses)).order_by(KBAsset.asset_index).all()
            grouped: dict[str, list[dict]] = {}
            for row in rows:
                key = row.chunk_id or f"{ASSET_ROW_PREFIX}{row.asset_id}"
                bucket = grouped.setdefault(key, [])
                if len(bucket) >= max_per_chunk:
                    continue
                bucket.append(
                    {
                        "asset_id": row.asset_id,
                        "kind": row.kind,
                        "url": asset_public_url(row.asset_id),
                        "caption": row.caption or row.text_content or "",
                        "locator": row.locator or {},
                    }
                )
            return grouped
    except Exception as exc:
        logger.warning("检索结果附图失败（不影响文本结果）: %s", exc)
        return {}

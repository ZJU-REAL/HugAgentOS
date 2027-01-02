"""知识库文档索引的持久化作业队列。

每次认领都发一个新的令牌（``claim``）。写分块、写终态之前都要用 :func:`lock_claimed` 核对
令牌：文档被重新排队、被删、被别的进程接手之后，旧的那次运行就不能再写任何东西。
"""

from __future__ import annotations
from core.foundation.infra.time import utc_now

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence

import sqlalchemy as sa
from features.knowledge.constants import INDEX_QUEUE_SIGNAL
from features.knowledge.models import KBDocument, KBSpace
from core.foundation.db.json_merge import merge_json
from core.foundation.infra.change_signal import announce_on_commit
from core.foundation.infra.logging import get_logger
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

logger = get_logger(__name__)

STATUS_QUEUED = "processing"
STATUS_RUNNING = "indexing"
STATUS_FAILED = "failed"
_STATUS_COMPLETED = "completed"

# 心跳停摆多久算僵尸。索引单篇可以跑很久（逐块 LLM 抽词/造问都是网络等待），
# 这个窗口必须显著大于最慢的单篇，否则会把还在干活的任务判死、重复索引。
STALE_AFTER = timedelta(minutes=30)

_F_CLAIMED_BY = "indexing_claimed_by"
_F_CLAIM = "indexing_claim"
_F_HEARTBEAT = "indexing_heartbeat"
_F_ATTEMPT = "indexing_attempt"
_F_PARAMS = "indexing_params"
_F_RETRY_AT = "indexing_retry_at"

# 单篇最多重试几次。超过就落 failed，避免"必然失败的文档"被反复回收、
# 永远占着 worker 的并发位。
MAX_ATTEMPTS = 3

# 第 N 次失败后隔多久再试：马上重试多半还撞在同一次故障上，几秒就把次数用完
_RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=5))

class IndexClaimLost(RuntimeError):
    """这次运行已经不是文档的持有者（重新排队、已删除或被接手），不许再写结果。"""

def _meta(doc: KBDocument) -> Dict[str, Any]:
    return dict(doc.extra_data or {})

def _write_meta(doc: KBDocument, meta: Dict[str, Any]) -> None:
    doc.extra_data = meta
    flag_modified(doc, "extra_data")

def _settle(doc: KBDocument, meta: Dict[str, Any], status: str, error: Optional[str] = None) -> None:
    """清掉认领痕迹与上一轮的错误并转到 ``status``；``error`` 只在落 failed 时给，前端直接展示。"""
    for key in (_F_CLAIMED_BY, _F_CLAIM, _F_HEARTBEAT, _F_RETRY_AT, "indexing_error", "indexing_failed_at"):
        meta.pop(key, None)
    if error is not None:
        meta["indexing_error"] = error[:1000]
        meta["indexing_failed_at"] = utc_now().isoformat()
    _write_meta(doc, meta)
    doc.indexing_status = status

def _requeue(db: Session, doc: KBDocument, meta: Dict[str, Any]) -> None:
    _settle(doc, meta, STATUS_QUEUED)
    # 提交后叫醒各进程的索引 worker；没收到也不丢，下一次轮询照样能看到
    announce_on_commit(db, INDEX_QUEUE_SIGNAL)

def _space_is_live():
    """知识库被删后，它名下的文档不再认领、也不再写入。"""
    return ~sa.exists().where(KBSpace.kb_id == KBDocument.kb_id, KBSpace.deleted_at.isnot(None))

def lock_claimed(db: Session, document_id: str, claim: str) -> KBDocument:
    """锁住文档行并确认 ``claim`` 仍然有效；否则抛 :class:`IndexClaimLost`。锁随事务结束释放。"""
    doc = (
        db.query(KBDocument)
        .filter(
            KBDocument.document_id == document_id,
            KBDocument.indexing_status == STATUS_RUNNING,
            KBDocument.deleted_at.is_(None),
            _space_is_live(),
        )
        .populate_existing()
        .with_for_update()
        .first()
    )
    if doc is None or not claim or _meta(doc).get(_F_CLAIM) != claim:
        db.rollback()
        raise IndexClaimLost(document_id)
    return doc

def enqueue(
    db: Session,
    doc: KBDocument,
    *,
    user_id: str,
    chunk_method: str,
    indexing_config: Optional[dict] = None,
    index_modes: Optional[Sequence[str]] = None,
    commit: bool = True,
) -> None:
    """把文档排进索引队列；正在跑的那一次随之失去持有权。"""
    db.flush()
    db.refresh(doc, with_for_update=True)
    meta = _meta(doc)
    meta[_F_PARAMS] = {
        "user_id": user_id,
        "chunk_method": chunk_method,
        "indexing_config": indexing_config,
        "index_modes": list(index_modes) if index_modes is not None else None,
    }
    meta[_F_ATTEMPT] = 0
    _requeue(db, doc, meta)
    if commit:
        db.commit()

def release_stale(db: Session) -> int:
    """把心跳停摆的 ``indexing`` 文档回收成 ``processing``，等下一轮重新认领。"""
    stale_before = utc_now() - STALE_AFTER

    def is_stale(meta: Mapping[str, Any]) -> bool:
        beat = _parse_ts(meta.get(_F_HEARTBEAT))
        return beat is None or beat <= stale_before

    running = (
        db.query(KBDocument.document_id, KBDocument.extra_data)
        .filter(KBDocument.indexing_status == STATUS_RUNNING, KBDocument.deleted_at.is_(None))
        .all()
    )
    released = 0
    for document_id, extra_data in running:
        if not is_stale(extra_data or {}):
            continue  # 还在跳，别动
        doc = (
            db.query(KBDocument)
            .filter(KBDocument.document_id == document_id, KBDocument.indexing_status == STATUS_RUNNING)
            .populate_existing()
            .with_for_update(skip_locked=True)
            .first()
        )
        # 上锁之后再看一眼：读到加锁之间，它可能已被别的进程回收并重新认领
        if doc is None or not is_stale(_meta(doc)):
            db.rollback()
            continue
        meta = _meta(doc)
        holder = meta.get(_F_CLAIMED_BY) or "?"
        _requeue(db, doc, meta)
        db.commit()
        logger.warning("[kb-index] 回收僵尸索引任务 %s（原持有者 %s）", document_id, holder)
        released += 1
    return released

def release_claims(db: Session, claims: Mapping[str, str]) -> int:
    """停机时把没跑完的文档 ``{claim: document_id}`` 退回队列，这一次不算进重试次数。"""
    released = 0
    for claim, document_id in claims.items():
        try:
            doc = lock_claimed(db, document_id, claim)
        except IndexClaimLost:
            continue
        meta = _meta(doc)
        meta[_F_ATTEMPT] = max(int(meta.get(_F_ATTEMPT) or 1) - 1, 0)
        _requeue(db, doc, meta)
        db.commit()
        released += 1
    return released

def claim_next(db: Session, worker_id: str) -> Optional[Dict[str, Any]]:
    """认领一篇排队中的文档，返回执行所需的快照（纯 dict，可跨线程用）；None 表示队列空了。"""
    retry_at = KBDocument.extra_data[_F_RETRY_AT].as_string()
    while True:
        candidate = (
            db.query(KBDocument.document_id)
            .filter(
                KBDocument.indexing_status == STATUS_QUEUED,
                KBDocument.deleted_at.is_(None),
                _space_is_live(),
                sa.or_(retry_at.is_(None), retry_at <= utc_now().isoformat()),
            )
            .order_by(KBDocument.uploaded_at)
            .first()
        )
        if candidate is None:
            return None
        won = (
            db.query(KBDocument)
            .filter(
                KBDocument.document_id == candidate.document_id,
                KBDocument.indexing_status == STATUS_QUEUED,
                KBDocument.deleted_at.is_(None),
            )
            .update({"indexing_status": STATUS_RUNNING}, synchronize_session=False)
        )
        if not won:
            db.rollback()
            continue
        # 与上面的更新同一次提交：别人看到 indexing 时，令牌和心跳必须已经在了。
        # 已到重试上限的接着看下一篇，不空等下一轮
        snapshot = _start_attempt(db, candidate.document_id, worker_id)
        if snapshot is not None:
            return snapshot

def _start_attempt(db: Session, document_id: str, worker_id: str) -> Optional[Dict[str, Any]]:
    """给刚认领到的文档记一次尝试并提交；尝试次数用尽时返回 None。"""
    doc = db.query(KBDocument).filter(KBDocument.document_id == document_id).populate_existing().one()
    meta = _meta(doc)
    attempt = int(meta.get(_F_ATTEMPT) or 0) + 1
    if attempt > MAX_ATTEMPTS:
        # 已经试到头了就别再放它进来。这条守卫针对的是"跑着跑着把进程带走"的文档
        # （比如解析时 OOM）：那种任务不会走到失败分支，只会被僵尸回收重排，没有
        # 上限就会一直循环，永远占着一个并发位。
        _settle(doc, meta, STATUS_FAILED, f"索引连续失败 {MAX_ATTEMPTS} 次，已停止重试")
        db.commit()
        logger.error("[kb-index] 文档 %s 重试已达上限，置 failed", document_id)
        return None
    claim = uuid.uuid4().hex
    meta[_F_ATTEMPT] = attempt
    meta[_F_CLAIMED_BY] = worker_id
    meta[_F_CLAIM] = claim
    meta[_F_HEARTBEAT] = utc_now().isoformat()
    meta.pop(_F_RETRY_AT, None)
    _write_meta(doc, meta)
    db.commit()
    params = meta.get(_F_PARAMS) or {}
    space = _params_from_space(db, doc.kb_id)
    db.commit()
    return {
        "document_id": doc.document_id,
        "kb_id": doc.kb_id,
        "title": doc.title,
        "mime_type": doc.mime_type,
        "storage_key": doc.storage_key,
        "attempt": attempt,
        "claim": claim,
        # 向量行一律记在库主名下：私有库按库主检索，记成操作者（比如代为重新索引的
        # 管理员）的话，库主就搜不到了
        "user_id": space.get("user_id") or params.get("user_id") or "",
        "chunk_method": params.get("chunk_method")
        or (space.get("chunk_method") if not params else None)
        or "structured",
        "indexing_config": params.get("indexing_config")
        or (space.get("indexing_config") if not params else None),
        "index_modes": params.get("index_modes"),
    }

def _params_from_space(db: Session, kb_id: str) -> Dict[str, Any]:
    space = db.query(KBSpace).filter(KBSpace.kb_id == kb_id).first()
    if space is None:
        return {}
    extra = space.extra_data if isinstance(space.extra_data, dict) else {}
    return {
        "user_id": space.user_id,
        "chunk_method": space.chunk_method,
        "indexing_config": extra.get("indexing_config"),
    }

def heartbeat(db: Session, claims: Mapping[str, str]) -> None:
    """给在飞的文档 ``{claim: document_id}`` 统一续心跳；已经不归自己的不动。"""
    stamp = utc_now().isoformat()
    for claim, document_id in claims.items():
        merge_json(
            db,
            KBDocument.extra_data,
            sa.and_(
                KBDocument.document_id == document_id,
                KBDocument.indexing_status == STATUS_RUNNING,
                KBDocument.extra_data[_F_CLAIM].as_string() == claim,
            ),
            {_F_HEARTBEAT: stamp},
        )
    db.commit()

def complete(db: Session, document_id: str, claim: str) -> None:
    """索引完成。"""
    doc = lock_claimed(db, document_id, claim)
    _settle(doc, _meta(doc), _STATUS_COMPLETED)
    db.commit()

def fail(db: Session, document_id: str, claim: str, error: str) -> None:
    """重试也没用的失败：直接落 ``failed``。"""
    doc = lock_claimed(db, document_id, claim)
    _settle(doc, _meta(doc), STATUS_FAILED, error)
    db.commit()

def give_up_or_requeue(db: Session, document_id: str, claim: str, error: str) -> None:
    """任务异常收场：还有重试额度就隔一会儿再试，否则落 ``failed``。"""
    doc = lock_claimed(db, document_id, claim)
    meta = _meta(doc)
    attempt = int(meta.get(_F_ATTEMPT) or 0)
    if attempt < MAX_ATTEMPTS:
        _settle(doc, meta, STATUS_QUEUED)
        delay = _RETRY_DELAYS[min(max(attempt, 1), len(_RETRY_DELAYS)) - 1]
        _write_meta(doc, {**meta, _F_RETRY_AT: (utc_now() + delay).isoformat()})
        db.commit()
        logger.warning("[kb-index] 文档 %s 第 %d 次索引失败，%s 后重试：%s", document_id, attempt, delay, error)
        return
    _settle(doc, meta, STATUS_FAILED, error)
    db.commit()
    logger.error("[kb-index] 文档 %s 重试 %d 次仍失败，置 failed：%s", document_id, attempt, error)

def _parse_ts(value: Any) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed

def pending_document_ids(db: Session, kb_id: str) -> List[str]:
    """某知识库里还没索引完的文档 ID（排队中 + 正在跑）。"""
    rows = (
        db.query(KBDocument.document_id)
        .filter(
            KBDocument.kb_id == kb_id,
            KBDocument.deleted_at.is_(None),
            KBDocument.indexing_status.in_((STATUS_QUEUED, STATUS_RUNNING)),
        )
        .all()
    )
    return [r[0] for r in rows]

"""Wiki 作业的入队与认领。"""

from __future__ import annotations

import logging
from core.foundation.infra.time import utc_now
from datetime import timedelta
from typing import List, Optional, Sequence

from features.knowledge.models import KBWikiJob
from features.knowledge.wiki.store import _new_id
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from features.knowledge.constants import JOB_FINALIZE, JOB_INGEST, JOB_RETRACT

logger = logging.getLogger(__name__)

# 心跳超过这个时长没更新，就认为持有者已经死了，作业可被重新认领
STALE_AFTER = timedelta(minutes=15)

def _enqueue_documents(db: Session, kb_id: str, document_ids: Sequence[str], job_type: str) -> Optional[KBWikiJob]:
    ids = [str(d).strip() for d in document_ids if str(d or "").strip()]
    if not kb_id or not ids:
        return None
    job = KBWikiJob(
        job_id=_new_id("kbwj"),
        kb_id=kb_id,
        job_type=job_type,
        payload={"document_ids": ids},
        status="pending",
        progress={"stage": "排队中", "done": 0, "total": len(ids)},
    )
    db.add(job)
    db.commit()
    logger.info("Wiki %s 作业入队 kb=%s docs=%d job=%s", job_type, kb_id, len(ids), job.job_id)
    return job

def enqueue_ingest(db: Session, kb_id: str, document_ids: Sequence[str]) -> Optional[KBWikiJob]:
    """为一批文档排一个摄入作业。"""
    return _enqueue_documents(db, kb_id, document_ids, JOB_INGEST)

def enqueue_retract(db: Session, kb_id: str, document_ids: Sequence[str]) -> Optional[KBWikiJob]:
    """文档被删后排一个血缘摘除作业。"""
    return _enqueue_documents(db, kb_id, document_ids, JOB_RETRACT)

def _find_open_finalize(db: Session, kb_id: str) -> Optional[KBWikiJob]:
    return (
        db.query(KBWikiJob)
        .filter(
            KBWikiJob.kb_id == kb_id,
            KBWikiJob.job_type == JOB_FINALIZE,
            KBWikiJob.status.in_(("pending", "running")),
        )
        .first()
    )

def enqueue_finalize(db: Session, kb_id: str) -> Optional[KBWikiJob]:
    """排一个收尾作业；同一知识库已有未完成的收尾时直接复用，不重复排。"""
    if not kb_id:
        return None
    existing = _find_open_finalize(db, kb_id)
    if existing:
        return existing
    job = KBWikiJob(
        job_id=_new_id("kbwj"),
        kb_id=kb_id,
        job_type=JOB_FINALIZE,
        payload={},
        status="pending",
        progress={"stage": "排队中", "done": 0, "total": 1},
    )
    db.add(job)
    try:
        db.commit()
    except IntegrityError:
        # 另一个进程刚好排了同一个收尾——那正是我们想要的结果
        db.rollback()
        return _find_open_finalize(db, kb_id)
    return job

def _mark_running(db: Session, job_id: str, expected_status: str, worker_id: str) -> int:
    """条件更新认领：多个进程同时抢时只有一个能改到行。不提交。"""
    now = utc_now()
    return (
        db.query(KBWikiJob)
        .filter(KBWikiJob.job_id == job_id, KBWikiJob.status == expected_status)
        .update(
            {
                "status": "running",
                "claimed_by": worker_id,
                "claimed_at": now,
                "heartbeat_at": now,
                "attempt": KBWikiJob.attempt + 1,
                "updated_at": now,
            },
            synchronize_session=False,
        )
    )

def claim_next_job(db: Session, worker_id: str) -> Optional[KBWikiJob]:
    """认领一个待跑作业。"""
    stale_before = utc_now() - STALE_AFTER
    busy_kbs = db.query(KBWikiJob.kb_id).filter(KBWikiJob.status == "running", KBWikiJob.heartbeat_at >= stale_before)
    while True:
        candidate = (
            db.query(KBWikiJob)
            .filter(
                or_(
                    KBWikiJob.status == "pending",
                    (KBWikiJob.status == "running") & (KBWikiJob.heartbeat_at < stale_before),
                ),
                KBWikiJob.kb_id.notin_(busy_kbs),
            )
            # 收尾排在摄入之后：一批文档还没写完就收尾，索引页会立刻过期
            .order_by(KBWikiJob.job_type.desc(), KBWikiJob.created_at)
            .populate_existing()
            .first()
        )
        if candidate is None:
            return None
        previous_status, previous_holder = candidate.status, candidate.claimed_by
        # 把进程带走的作业走不到失败分支，只会被回收；次数上限要在认领这一侧兜住
        if previous_status == "running" and candidate.attempt >= candidate.max_attempts:
            fail_jobs(db, [candidate], f"连续 {candidate.attempt} 次执行中断，已停止重试")
            continue
        updated = _mark_running(db, candidate.job_id, previous_status, worker_id)
        db.commit()
        if not updated:
            return None  # 被别人抢走了，下一轮再来
        db.refresh(candidate)
        if previous_status == "running":
            logger.warning("回收僵尸 Wiki 作业 %s（原持有者 %s）", candidate.job_id, previous_holder)
        return candidate

def claim_sibling_ingest_jobs(db: Session, worker_id: str, kb_id: str, limit: int) -> List[KBWikiJob]:
    """再认领同一知识库的若干个待跑摄入作业，与首个作业合成一批；合计最多 ``limit`` 篇文档。"""
    if limit <= 0:
        return []
    candidates = (
        db.query(KBWikiJob)
        .filter(
            KBWikiJob.kb_id == kb_id,
            KBWikiJob.job_type == JOB_INGEST,
            KBWikiJob.status == "pending",
        )
        .order_by(KBWikiJob.created_at)
        .limit(limit)
        .all()
    )
    claimed = []
    for job in candidates:
        documents = len((job.payload or {}).get("document_ids") or [])
        if documents > limit:
            break
        if _mark_running(db, job.job_id, "pending", worker_id):
            claimed.append(job)
            limit -= documents
    db.commit()
    if claimed:
        logger.info("Wiki 合批：额外认领 %d 个同库摄入作业 kb=%s", len(claimed), kb_id)
    return claimed

def finish_jobs(
    db: Session, job_ids: Sequence[str], *, progress: Optional[dict] = None, incomplete: Optional[str] = None
) -> None:
    """批量结单。合批处理时首个作业与被并入的兄弟作业一起收尾；``incomplete`` 说明为什么没做完。"""
    if not job_ids:
        return
    db.query(KBWikiJob).filter(KBWikiJob.job_id.in_(list(job_ids))).update(
        {
            "status": "succeeded",
            "finished_at": utc_now(),
            "updated_at": utc_now(),
            "last_error": incomplete,
            **({"progress": progress} if progress is not None else {}),
        },
        synchronize_session=False,
    )
    db.commit()

def heartbeat(db: Session, job_ids: Sequence[str], progress: Optional[dict] = None) -> None:
    values = {"heartbeat_at": utc_now(), "updated_at": utc_now()}
    if progress is not None:
        values["progress"] = progress
    db.query(KBWikiJob).filter(KBWikiJob.job_id.in_(list(job_ids))).update(values, synchronize_session=False)
    db.commit()

def finish_job(db: Session, job_id: str, *, progress: Optional[dict] = None) -> None:
    finish_jobs(db, [job_id], progress=progress)

def fail_jobs(db: Session, jobs: Sequence[KBWikiJob], error: str) -> None:
    """作业失败：还有重试机会就退回 pending，否则终结。合批的作业要一起处理，漏掉的会占住整个库。"""
    for job in jobs:
        exhausted = int(job.attempt or 0) >= int(job.max_attempts or 3)
        db.query(KBWikiJob).filter(KBWikiJob.job_id == job.job_id).update(
            {
                "status": "failed" if exhausted else "pending",
                "last_error": str(error)[:2000],
                "updated_at": utc_now(),
                **({"finished_at": utc_now()} if exhausted else {}),
            },
            synchronize_session=False,
        )
        if exhausted:
            logger.error("Wiki 作业 %s 重试耗尽，终止：%s", job.job_id, error)
        else:
            logger.warning("Wiki 作业 %s 失败，将重试（第 %s 次）：%s", job.job_id, job.attempt, error)
    db.commit()

def _unresolved_error(db: Session, kb_id: str) -> Optional[str]:
    """最近一次没做成的原因；之后同样的文档已经成功做过，就不再提。"""
    problem = (
        db.query(KBWikiJob.job_type, KBWikiJob.payload, KBWikiJob.last_error, KBWikiJob.finished_at)
        .filter(
            KBWikiJob.kb_id == kb_id,
            KBWikiJob.status.in_(("failed", "succeeded")),
            KBWikiJob.last_error.isnot(None),
            KBWikiJob.finished_at.isnot(None),
        )
        .order_by(KBWikiJob.finished_at.desc())
        .first()
    )
    if problem is None:
        return None
    later = (
        db.query(KBWikiJob.payload)
        .filter(
            KBWikiJob.kb_id == kb_id,
            KBWikiJob.job_type == problem.job_type,
            KBWikiJob.status == "succeeded",
            KBWikiJob.last_error.is_(None),
            KBWikiJob.finished_at > problem.finished_at,
        )
        .all()
    )
    redone = {doc for (payload,) in later for doc in (payload or {}).get("document_ids") or []}
    if later and redone.issuperset((problem.payload or {}).get("document_ids") or []):
        return None
    return problem.last_error

def kb_job_summary(db: Session, kb_id: str) -> dict:
    """某知识库的 Wiki 作业概览，供前端展示生成进度。"""
    counts = dict(
        db.query(KBWikiJob.status, func.count())
        .filter(KBWikiJob.kb_id == kb_id)
        .group_by(KBWikiJob.status)
        .all()
    )
    running = int(counts.get("running", 0))
    pending = int(counts.get("pending", 0))
    failed = int(counts.get("failed", 0))
    active = (
        db.query(KBWikiJob)
        .filter(KBWikiJob.kb_id == kb_id, KBWikiJob.status == "running")
        .order_by(KBWikiJob.claimed_at.desc())
        .first()
        if running
        else None
    )
    return {
        "running": running,
        "pending": pending,
        "failed": failed,
        "generating": bool(running or pending),
        "progress": (active.progress if active else {}) or {},
        "last_error": _unresolved_error(db, kb_id),
    }

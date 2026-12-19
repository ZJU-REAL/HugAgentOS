"""Autonomous Loop service layer — CRUD + audit persistence."""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from core.db.models import AgentLoop, LoopIteration
from core.infra.logging import get_logger
from core.infra.time import utc_now

logger = get_logger(__name__)


class LoopService:
    def __init__(self, db: Session):
        self.db = db

    def _finish(self, commit: bool = True) -> None:
        self.db.commit() if commit else self.db.flush()

    def create_loop(
        self, *, user_id: str, title: str, goal_spec: Dict[str, Any], budget: Dict[str, Any],
        chat_id: Optional[str] = None, project_id: Optional[str] = None,
    ) -> AgentLoop:
        meta: Dict[str, Any] = {"project_id": project_id} if project_id else {}
        loop = AgentLoop(
            loop_id=f"loop_{uuid.uuid4().hex[:16]}", user_id=user_id, chat_id=chat_id,
            title=title or (goal_spec.get("objective", "")[:80]),
            goal_spec=goal_spec, budget=budget, status="created", extra_data=(meta or None),
        )
        self.db.add(loop)
        self.db.commit()
        self.db.refresh(loop)
        return loop

    def get_loop(self, loop_id: str, *, user_id: Optional[str] = None) -> Optional[AgentLoop]:
        q = self.db.query(AgentLoop).filter(AgentLoop.loop_id == loop_id)
        return (q.filter(AgentLoop.user_id == user_id) if user_id is not None else q).first()

    def list_loops(self, user_id: str, *, limit: int = 50) -> List[AgentLoop]:
        return self.db.query(AgentLoop).filter(AgentLoop.user_id == user_id).order_by(AgentLoop.created_at.desc()).limit(limit).all()

    def list_iterations(self, loop_id: str) -> List[LoopIteration]:
        return self.db.query(LoopIteration).filter(LoopIteration.loop_id == loop_id).order_by(LoopIteration.seq).all()

    def save_start_params(self, loop_id: str, params: Dict[str, Any]) -> None:
        loop = self.get_loop(loop_id)
        if not loop:
            return
        meta = dict(loop.extra_data or {})
        meta["start_params"] = {k: v for k, v in params.items() if v not in (None, "")}
        loop.extra_data, loop.updated_at = meta, utc_now()
        self.db.commit()

    def get_start_params(self, loop_id: str) -> Dict[str, Any]:
        loop = self.get_loop(loop_id)
        params = ((loop.extra_data or {}).get("start_params") if loop else None) or {}
        return dict(params) if isinstance(params, dict) else {}

    def push_steering(self, loop_id: str, message: str) -> bool:
        loop = self.get_loop(loop_id)
        if not loop or not message.strip():
            return False
        meta = dict(loop.extra_data or {})
        queue = list(meta.get("steering") or [])
        queue.append(message.strip()[:2000])
        meta["steering"] = queue[-10:]
        loop.extra_data, loop.updated_at = meta, utc_now()
        self.db.commit()
        return True

    def consume_steering(self, loop_id: str, *, commit: bool = True) -> List[str]:
        loop = self.get_loop(loop_id)
        if not loop:
            return []
        meta = dict(loop.extra_data or {})
        queue = list(meta.get("steering") or [])
        if queue:
            meta["steering"] = []
            loop.extra_data = meta
            self._finish(commit)
        return queue

    def mark_interrupted(self, loop_id: str, reason: str = "") -> None:
        loop = self.get_loop(loop_id)
        if not loop or loop.status != "running":
            return
        loop.status = "interrupted"
        if reason:
            loop.result_summary = reason[:2000]
        loop.updated_at = utc_now()
        self.db.commit()

    def mark_running(self, loop_id: str, *, workspace_session: Optional[str] = None, commit: bool = True) -> None:
        loop = self.get_loop(loop_id)
        if not loop:
            return
        loop.status = "running"
        if workspace_session:
            loop.workspace_session = workspace_session
        loop.updated_at = utc_now()
        self._finish(commit)

    def save_ledger(self, loop_id: str, ledger: Dict[str, Any], *, commit: bool = True) -> None:
        loop = self.get_loop(loop_id)
        if not loop:
            return
        meta = dict(loop.extra_data or {})
        meta["ledger"] = ledger
        loop.extra_data = meta
        try:
            loop.iteration_count = int(ledger.get("iteration", loop.iteration_count) or 0)
        except (TypeError, ValueError):
            pass
        loop.updated_at = utc_now()
        self._finish(commit)

    def load_ledger(self, loop_id: str) -> Optional[Dict[str, Any]]:
        loop = self.get_loop(loop_id)
        ledger = (loop.extra_data or {}).get("ledger") if loop else None
        return ledger if isinstance(ledger, dict) and ledger.get("requirements") else None

    def persist_result(self, loop_id: str, result: Any, *, commit: bool = True) -> None:
        loop = self.get_loop(loop_id)
        if not loop:
            logger.warning("persist_result: loop %s not found", loop_id)
            return
        loop.status = result.status
        loop.iteration_count = result.iterations
        loop.tokens_spent = int(result.tokens_spent)
        loop.final_score = result.final_score
        loop.result_summary = (result.reason or "")[:2000]
        loop.updated_at = utc_now()
        self.db.query(LoopIteration).filter(LoopIteration.loop_id == loop_id).delete()
        for rec in result.history:
            self.db.add(LoopIteration(
                iteration_id=f"it_{uuid.uuid4().hex[:16]}", loop_id=loop_id,
                seq=rec.get("seq", 0), verdict=rec.get("verdict"), score=rec.get("score"),
                reasoning=(rec.get("reason") or "")[:4000], tool_calls=rec.get("tool_calls", 0),
                tokens=rec.get("tokens", 0), decided_by=rec.get("decided_by"),
            ))
        self._finish(commit)

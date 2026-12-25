"""Tool-call log helpers for streaming SSE event processing."""

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional

from core.infra.text_bounds import bound_result_for_display

logger = logging.getLogger(__name__)

_SUBSTEP_OUTPUT_CAP = 16000
_SUBSTEP_MAX_STEPS = 200
# The \u escapes that can spell a letter of "error" (JSON allows either hex case).
_ERROR_LETTER_ESCAPE = re.compile(r"\\u00(?:65|72|6[fF])")


def now_ms() -> int:
    """Epoch wall-clock milliseconds (shared across browser and DB replay)."""
    return int(time.time() * 1000)


class SegmentRecorder:
    """Record the ordered display segments (text, thinking, tool, compaction) while streaming."""

    def __init__(self) -> None:
        self._segments: List[Dict[str, Any]] = []
        self._pending_text = ""
        self._placed_tools = 0

    def reset(self, *, preserve_compaction: bool = False) -> None:
        """Start a fresh assistant message."""
        self._segments = [s for s in self._segments if preserve_compaction and s.get("type") == "compaction"]
        self._pending_text = ""
        self._placed_tools = 0

    def add_text(self, delta: str) -> None:
        if delta:
            self._pending_text += delta

    def _flush_text(self) -> None:
        if self._pending_text:
            self._segments.append({"type": "text", "text": self._pending_text})
            self._pending_text = ""

    def add_thinking(self, index: int) -> None:
        self._flush_text()
        self._segments.append({"type": "thinking", "index": index})

    def add_tools(self, tool_calls_log: List[Dict[str, Any]]) -> None:
        if len(tool_calls_log) <= self._placed_tools:
            return
        self._flush_text()
        self._segments.extend({"type": "tool", "index": i} for i in range(self._placed_tools, len(tool_calls_log)))
        self._placed_tools = len(tool_calls_log)

    def add_compaction(self, event: Dict[str, Any]) -> None:
        self._flush_text()
        for i, seg in enumerate(self._segments):
            if seg.get("type") == "compaction" and seg.get("progress", {}).get("id") == event["id"]:
                self._segments[i] = {"type": "compaction", "progress": dict(event)}
                return
        self._segments.append({"type": "compaction", "progress": dict(event)})

    def payload(self) -> Optional[List[Dict[str, Any]]]:
        self._flush_text()
        return self.snapshot()

    def snapshot(self) -> Optional[List[Dict[str, Any]]]:
        """Read-only view keeping any open text run in progress."""
        segments = list(self._segments)
        if self._pending_text:
            segments.append({"type": "text", "text": self._pending_text})
        return segments or None


def _copy_truthy(dst: Dict[str, Any], src: dict, *keys: str) -> Dict[str, Any]:
    for key in keys:
        if src.get(key):
            dst[key] = src[key]
    return dst


def build_thinking_event(chunk: dict, chat_id: str) -> Dict[str, Any]:
    """Translate a ``thinking`` workflow chunk into its SSE event dict."""
    evt: Dict[str, Any] = {"type": "thinking", "chat_id": chat_id}
    if "delta" in chunk:
        evt["delta"] = chunk.get("delta", "")
    else:
        evt["message"] = chunk.get("message", "正在思考...")
    return evt


def build_tool_call_start_event(chunk: dict, chat_id: str) -> Dict[str, Any]:
    """Build the transient event that opens one tool card by stable id."""
    return _copy_truthy({
        "type": "tool_call_start",
        "tool_name": chunk.get("tool_name"),
        "tool_display_name": chunk.get("tool_display_name"),
        "tool_id": chunk.get("tool_id"),
        "chat_id": chat_id,
    }, chunk, "scope")


def build_tool_call_delta_event(chunk: dict, chat_id: str) -> Dict[str, Any]:
    """Build one incremental JSON-argument fragment for an open tool card."""
    return _copy_truthy({
        "type": "tool_call_delta",
        "tool_name": chunk.get("tool_name"),
        "tool_id": chunk.get("tool_id"),
        "arguments_delta": chunk.get("arguments_delta", ""),
        "chat_id": chat_id,
    }, chunk, "scope")


def build_tool_call_event(chunk: dict, chat_id: str, tool_calls_log: list) -> Dict[str, Any]:
    """Build the ``tool_call`` SSE event and upsert it into ``tool_calls_log``."""
    tc = _copy_truthy({
        "tool_name": chunk.get("tool_name"),
        "tool_display_name": chunk.get("tool_display_name"),
        "tool_args": chunk.get("tool_args", {}),
        "tool_id": chunk.get("tool_id"),
    }, chunk, "subagent_name", "scope")
    upsert_tool_call(tool_calls_log, tc)
    return {"type": "tool_call", **tc, "chat_id": chat_id}


def build_interaction_event(event_type: str, chunk: dict, chat_id: str) -> Dict[str, Any]:
    """Relay a confirm / design-pick / question signal."""
    public = {k: v for k, v in chunk.items() if not k.startswith("_") and k != "event"}
    return bound_result_for_display({**public, "type": event_type, "chat_id": chat_id})[0]


def _payload_carries_error(res: Any) -> bool:
    """True when top-level dict / JSON object (or MCP text block) carries a truthy ``error``."""
    payload = res
    if isinstance(payload, (list, tuple)):
        return any(
            _payload_carries_error(blk.get("text"))
            for blk in payload
            if isinstance(blk, dict) and isinstance(blk.get("text"), str)
        )
    if isinstance(payload, str):
        # JSON spells the key literally or escapes some of its letters; with
        # neither present no parse can find it, so most results skip the parse
        # (escaped non-ASCII text, such as Chinese, does not count).
        if '"error"' not in payload and not _ERROR_LETTER_ESCAPE.search(payload):
            return False
        text = payload.strip()
        if not text.startswith("{"):
            return False
        try:
            payload = json.loads(text)
        except Exception:  # noqa: BLE001
            return False
    return isinstance(payload, dict) and bool(payload.get("error"))


def build_tool_result_event(chunk: dict, chat_id: str, tool_calls_log: list) -> Dict[str, Any]:
    """Build the ``tool_result`` SSE event and attach the full result to ``tool_calls_log``."""
    tid, tn, res = chunk.get("tool_id"), chunk.get("tool_name"), chunk.get("result", {})
    raw_status = str(chunk.get("status") or "success").lower()
    if raw_status == "interrupted":
        status = "interrupted"
    elif raw_status in {"error", "denied"} or _payload_carries_error(res):
        status = "error"
    else:
        status = "success"
    display_res, _ = bound_result_for_display(res)
    evt = _copy_truthy({
        "type": "tool_result", "tool_name": tn, "result": display_res,
        "tool_id": tid, "chat_id": chat_id,
        "citations": chunk.get("citations", []), "status": status,
    }, chunk, "subagent_name", "scope")
    duration_ms = attach_tool_result(tool_calls_log, tid, tn, res, status=status)
    if duration_ms is not None:
        evt["duration_ms"] = duration_ms
    return evt


def upsert_tool_call(tool_calls_log: list, tc: dict) -> None:
    """Merge a tool_call into an open log entry by tool_id, or append a new stamped entry."""
    tid = tc.get("tool_id")
    if tid:
        for existing in tool_calls_log:
            if existing.get("tool_id") == tid and "result" not in existing:
                if tc.get("tool_args"):
                    existing["tool_args"] = tc["tool_args"]
                if tc.get("tool_display_name"):
                    existing["tool_display_name"] = tc["tool_display_name"]
                return
    tc.setdefault("started_at", now_ms())
    tool_calls_log.append(tc)


def _settle_tool_call(tc: dict, res: Any, status: str) -> Optional[int]:
    tc["result"], tc["status"] = res, status
    started_at = tc.get("started_at")
    if not isinstance(started_at, int):
        return None
    tc["duration_ms"] = max(0, now_ms() - started_at)
    return tc["duration_ms"]


def attach_tool_result(
    tool_calls_log: list, tid: str, tn: str, res: Any, *, status: str = "success",
) -> Optional[int]:
    """Attach a tool_result to the matching tool_call entry in the log; return duration_ms if known."""
    if tid:
        matches = [tc for tc in tool_calls_log if tc.get("tool_id") == tid]
        target = next((tc for tc in matches if "result" not in tc), None) or (matches[0] if matches else None)
        if target is not None:
            return _settle_tool_call(target, res, status)
    if tid or tn:
        logger.log(
            logging.INFO if status == "interrupted" else logging.WARNING,
            "tool result %s (%s) has no call entry to close; recorded on its own",
            tid or "<no id>", tn or "<no name>",
        )
        tool_calls_log.append({"tool_name": tn, "tool_id": tid, "result": res, "status": status, "call_missing": True})
    return None


def _upsert_tool_step(steps: list, tid: Any, name: str, patch: dict) -> bool:
    """Merge a sub-tool step by toolId: on hit, merge patch (+name); otherwise append (subject to the step-count cap).

    Returns whether ``steps`` changed (False only when the cap dropped the step).

    A step is only merged when it has an id to be merged *by*. Without the
    guard, ``toolId == tid`` also holds for two id-less steps, so two sub-tools
    a sub-agent ran in parallel collapsed into a single step whose arguments and
    output came from different calls. The frontend counterpart in
    ``chatStream.ts::applySubagentEvent`` has always had this guard.
    """
    if tid:
        for s in steps:
            if s.get("kind") == "tool" and s.get("toolId") == tid:
                s.update(patch)
                if name:
                    s["name"] = name
                return True
    if len(steps) >= _SUBSTEP_MAX_STEPS:
        return False
    steps.append(
        {"kind": "tool", "toolId": tid, "name": name or "tool", "status": "running", **patch}
    )
    return True


def attach_subagent_step(tool_calls_log: list, parent_tool_id: str, ev: dict) -> bool:
    """Accumulate one subagent_event into the ``sub_steps`` of the matching
    call_subagent entry, so the sub-agent's internal process can be replayed
    after a refresh.

    Merge rules mirror the frontend's applySubagentEvent: tool_call is merged
    by tool_id (start has no args → end backfills them), tool_result backfills
    output/status, thinking is merged incrementally. Does **not** persist
    ``content`` (i.e. the sub-agent's answer itself, already in the
    call_subagent tool_result) nor start/end/error control events. Capped to
    prevent bloat.

    Returns whether a log entry changed, so the caller re-serializes the card
    only then.
    """
    if not parent_tool_id:
        return False
    # 批量作业的中途进度只活在实时流里：它贴的是 run_job 的工具卡，落库只会留下一行
    # 过期数字（刷新后 tool_result 才是结论），还会把 agent_name 写成「批量作业」污染
    # 那张卡的展示名。
    if ev.get("sub_type") == "job_progress":
        return False
    # 子步骤是父调用**还在跑的时候**冒出来的，所以同 id 的条目里认未收口的那条
    # （同 upsert_tool_call：跨轮复用 id 的网关会让一个 id 同时指向上一轮已结束的
    # 调用和这一轮正在跑的调用）。
    candidates = [tc for tc in tool_calls_log if tc.get("tool_id") == parent_tool_id]
    entry = next((tc for tc in candidates if "result" not in tc), None) or next(iter(candidates), None)
    if entry is None:
        return False

    changed = False
    if ev.get("agent_name") and not entry.get("subagent_name"):
        entry["subagent_name"] = ev["agent_name"]
        changed = True

    steps = entry.get("sub_steps")
    if steps is None:
        steps = entry["sub_steps"] = []
        changed = True
    st = ev.get("sub_type")
    if st == "tool_call":
        inp = ev.get("input")
        changed |= _upsert_tool_step(
            steps, ev.get("tool_id"), ev.get("tool_name"), {"input": inp} if inp is not None else {}
        )

    elif st == "tool_result":
        out = ev.get("output")
        if isinstance(out, str) and len(out) > _SUBSTEP_OUTPUT_CAP:
            out = out[:_SUBSTEP_OUTPUT_CAP] + "…（已截断）"
        status = "error" if ev.get("status") == "error" else "success"
        changed |= _upsert_tool_step(
            steps, ev.get("tool_id"), ev.get("tool_name"), {"output": out, "status": status}
        )
    elif st == "thinking":
        delta = ev.get("delta") or ""
        if not delta:
            return changed
        if steps and steps[-1].get("kind") == "thinking":
            cur = steps[-1].get("text") or ""
            if len(cur) < _SUBSTEP_OUTPUT_CAP:
                steps[-1]["text"] = cur + delta
                changed = True
        elif len(steps) < _SUBSTEP_MAX_STEPS:
            steps.append({"kind": "thinking", "text": delta})
            changed = True
    return changed

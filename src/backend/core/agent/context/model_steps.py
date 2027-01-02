"""Canonical per-step record of a turn, in the order the model produced it.

One assistant message row keeps two projections of the same turn. The display
columns (``content`` / ``thinking`` / ``tool_calls`` / ``metadata.segments``)
serve the chat UI. ``model_steps`` is the record the model's own history is
rebuilt from: one entry per model response with the exact blocks it returned,
one entry per tool result as it entered the context, and one entry per block a
hook injected into the context (attachment previews, reminders). Replaying it yields
the same message sequence the agent held in memory, so a later turn — or a
resumed one — sends the model what it actually said, step by step, instead of
a reassembly guessed from three separate columns.

The record is written by the run as steps complete, always in the shape
:func:`canonical_steps` defines, and read back by
``core.chat.compaction.history.normalize_rows``. Rows stored before that rule are
rewritten once (``core.foundation.db.upgrades.model_steps_upgrade``); replay checks the shape in the
same linear pass it already makes and only rebuilds a record that is not in it,
so a writer that stored an unanswered call can never make replay emit one.
"""

from __future__ import annotations

import operator
from typing import Any, Dict, Iterable, List, Mapping, Sequence

from core.agent.constants import SESSION_CONTEXT_META_KEY
from core.agent.context import tool_media_store
from core.agent.context.items import session_context_metadata
from core.foundation.infra.immutable import thaw_json

STEP_SCHEMA = "harness.steps.v1"
STEP_ASSISTANT = "assistant"
STEP_TOOL_RESULT = "tool_result"
STEP_CONTEXT = "context"
STATE_INTERRUPTED = "interrupted"
# Replay-only marker on a context row that preceded the user's message live.
BEFORE_INPUT_KEY = "_before_input"

_CANCELLED_TURN_MARKER = "[本轮回答被用户中断]"
# What records before the unknown-outcome wording put in place of a missing result,
# frozen here as stored data: the state and text that earlier code wrote.
_LEGACY_INTERRUPTED_OUTPUT = "[tool call was interrupted before it returned a result]"
_MISSING_RESULT = (
    "[tool result was not recorded; execution outcome is unknown (possibly interrupted)]"
)
_MEDIA_NOT_PERSISTED = (
    "[{media_type} media could not be saved into the replay record; it is not available"
    " in this history. Do not guess what it contained.]"
)


def plain_value(value: Any) -> Any:
    """``value`` as JSON data: models dumped, containers copied, other objects as text."""
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return plain_value(dump(mode="json"))
    if isinstance(value, Mapping):
        return {str(key): plain_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain_value(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _persistable_block(block: Any) -> Dict[str, Any]:
    """Model output block → JSON record. Transport ids of text/thinking are noise."""
    data = plain_value(block)
    if not isinstance(data, dict):
        raise ValueError(f"model output block must be a mapping, got {type(block).__name__}")
    block_type = str(data.get("type") or "")
    if not block_type:
        raise ValueError("model output block lacks a type")
    if block_type in {"text", "thinking"}:
        data.pop("id", None)
    elif block_type == "tool_call":
        # Runtime bookkeeping (permission state, suggested rules) is not part
        # of what the model said.
        data = {key: data.get(key) for key in ("type", "id", "name", "input")}
    return data


def _persistable_output(output: Any) -> Any:
    """Tool output as the model saw it, media included.

    Media is the one part too big to inline: the bytes go to the blob table
    keyed by their own sha256 (:mod:`core.agent.context.tool_media_store`) and the record
    keeps a reference, so a later turn replays the same pixels the model was
    shown rather than a note saying a picture used to be here. The reference
    travels all the way to context assembly, which resolves it; replay itself
    stays free of I/O. A write that fails says so in the record — the turn keeps
    running, but the history never pretends the media survived.
    """
    if isinstance(output, str) or output is None:
        return output
    if not isinstance(output, (list, tuple)):
        raise ValueError(
            f"tool result output must be text or a block list, got {type(output).__name__}"
        )
    blocks: List[Dict[str, Any]] = []
    for item in output:
        data = plain_value(item)
        if isinstance(data, str):
            blocks.append({"type": "text", "text": data})
            continue
        if not isinstance(data, dict):
            raise ValueError("tool result output block must be a mapping")
        block_type = str(data.get("type") or "")
        if block_type == "text":
            blocks.append({"type": "text", "text": str(data.get("text") or "")})
        elif block_type == "data":
            stored = tool_media_store.store(data)
            if stored is not None:
                blocks.append(stored)
            else:
                media_type = tool_media_store.media_type_of(data)
                blocks.append(
                    {
                        "type": "text",
                        "text": _MEDIA_NOT_PERSISTED.format(media_type=media_type),
                    }
                )
        else:
            raise ValueError(f"tool result output block type {block_type!r} is not recordable")
    return blocks


def record_assistant_step(
    blocks: Iterable[Any],
    *,
    provider: str,
    model: str,
    protocol: str,
) -> Dict[str, Any]:
    """One model response, exactly the blocks the provider returned."""
    return {
        "schema": STEP_SCHEMA,
        "kind": STEP_ASSISTANT,
        "provider": str(provider or ""),
        "model": str(model or ""),
        "protocol": str(protocol or ""),
        "blocks": [_persistable_block(block) for block in blocks],
    }


def record_tool_result_step(block: Any) -> Dict[str, Any]:
    """One tool result as it entered the context (after the runtime's own bounding)."""
    data = plain_value(block)
    if not isinstance(data, dict) or str(data.get("type") or "") != "tool_result":
        raise ValueError("a tool result step needs a tool_result block")
    return {
        "schema": STEP_SCHEMA,
        "kind": STEP_TOOL_RESULT,
        "blocks": [
            {
                "type": "tool_result",
                "id": str(data.get("id") or ""),
                "name": str(data.get("name") or ""),
                "output": _persistable_output(data.get("output")),
                "state": str(data.get("state") or "success"),
            }
        ],
    }


def record_context_step(item: Any, *, before_input: bool) -> Dict[str, Any]:
    """One hook-injected context item, as the model saw it.

    Without this record the next turn rebuilds history without the block, so its
    request diverges from the cached prefix right there and everything after it
    is billed again. ``before_input`` marks items added in ``on_reply``, which
    AgentScope places ahead of the user's message. Media goes to the blob table
    like tool media, so the caller runs this off the event loop when it has any.
    """
    content = thaw_json(item.content)
    if isinstance(content, Mapping):
        content = [content]
    blocks = (
        [{"type": "text", "text": str(content or "")}]
        if not isinstance(content, list)
        else _persistable_output(content)
    )
    return {
        "schema": STEP_SCHEMA,
        "kind": STEP_CONTEXT,
        "before_input": bool(before_input),
        "context_item": session_context_metadata(item),
        "blocks": blocks,
    }


def _context_row(step: Mapping[str, Any], blocks: List[Dict[str, Any]]) -> Dict[str, Any]:
    texts = [b for b in blocks if b.get("type") == "text"]
    # A text-only item rendered live as one text block; a plain string replays to the same.
    content: Any = texts[0]["text"] if len(blocks) == 1 and texts else blocks
    row: Dict[str, Any] = {"role": "user", "content": content}
    if isinstance(step.get("context_item"), Mapping):
        row[SESSION_CONTEXT_META_KEY] = dict(step["context_item"])
    if step.get("before_input"):
        row[BEFORE_INPUT_KEY] = True
    return row


def split_before_input(
    rows: List[Dict[str, Any]],
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Separate the rows that preceded the user's message live from the rest.

    Takes the fresh rows :func:`replay_rows` just built and drops the marker
    from them in place.
    """
    before: List[Dict[str, Any]] = []
    after: List[Dict[str, Any]] = []
    for row in rows:
        (before if row.pop(BEFORE_INPUT_KEY, False) else after).append(row)
    return before, after


def unknown_outcome_result(call_id: Any, name: Any) -> Dict[str, Any]:
    """The result a call gets when none was recorded: its outcome is unknown.

    A missing record does not prove whether the tool ran, so the model is told
    exactly that rather than that the call failed or never executed.
    """
    return {
        "type": "tool_result",
        "id": str(call_id or ""),
        "name": str(name or ""),
        "output": _MISSING_RESULT,
        "state": STATE_INTERRUPTED,
    }


def canonical_steps(steps: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The record in the shape it is stored in: every call answered at its boundary.

    Each tool call's result follows the assistant step that made it, before the
    next model response. A result recorded later moves up to its call; a call
    with no recorded result gets an explicit unknown-outcome result — a missing
    record does not prove whether the tool ran. Every write of a record goes
    through here, so replay can expand it as is. Pure: the input is not changed.
    """
    results = {
        str(block.get("id") or ""): block
        for step in steps
        for block in step.get("blocks") or []
        if block.get("type") == "tool_result"
    }
    out: List[Dict[str, Any]] = []
    pending: Dict[str, Mapping[str, Any]] = {}
    moved: set[str] = set()

    def flush() -> None:
        for call_id, call in pending.items():
            result = results.get(call_id)
            if result is not None:
                moved.add(call_id)
            else:
                result = unknown_outcome_result(call_id, call.get("name"))
            out.append({"schema": STEP_SCHEMA, "kind": STEP_TOOL_RESULT, "blocks": [dict(result)]})
        pending.clear()

    for original in steps:
        step = dict(original)
        blocks = [dict(b) for b in step.get("blocks") or []]
        if step.get("kind") == STEP_ASSISTANT:
            flush()
            pending.update(
                (str(b.get("id") or ""), b) for b in blocks if b.get("type") == "tool_call"
            )
        elif step.get("kind") == STEP_TOOL_RESULT:
            blocks = [
                dict(results.get(str(b.get("id") or ""), b))
                for b in blocks
                if str(b.get("id") or "") not in moved
            ]
            for block in blocks:
                pending.pop(str(block.get("id") or ""), None)
            if not blocks:
                continue
        step["blocks"] = blocks
        out.append(step)
    flush()
    return out


def _block_ids(step: Dict[str, Any]) -> List[str]:
    return [
        str(block.get("id") or "")
        for block in step.get("blocks") or []
        if block.get("type") in ("tool_call", "tool_result")
    ]


class GrowingRecord:
    """:func:`canonical_steps` of a growing record, recomputed only from where it can still change.

    The record only grows; a rewrite replaces the list (and so its steps). A
    prefix that ends right before a model response and has every call it makes
    answered inside it canonicalizes on its own, and nothing appended later
    changes it unless a later step reuses one of its call or result ids:
    ``canonical_steps(head + tail) == canonical_steps(head) + canonical_steps(tail)``.
    That prefix (``_source``) and its canonical form (``_head``) are kept; each
    call canonicalizes only the steps after it, and moves the cut forward to
    the latest response that starts with no call left open.
    """

    __slots__ = ("_source", "_head", "_ids")

    def __init__(self) -> None:
        self._source: List[Dict[str, Any]] = []
        self._head: List[Dict[str, Any]] = []
        self._ids: set = set()

    def of(self, record: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        cut = len(self._source)
        if cut > len(record) or not all(map(operator.is_, self._source, record)):
            self.__init__()
            cut = 0
        rest = record[cut:]
        ids_by_step = [_block_ids(step) for step in rest]
        if any(ident in self._ids for ids in ids_by_step for ident in ids):
            self.__init__()
            return canonical_steps(record)
        # Responses in ``rest`` before which no call is open.
        candidates, open_calls = [], set()
        for index, step in enumerate(rest):
            kind = step.get("kind")
            if index and kind == STEP_ASSISTANT and not open_calls:
                candidates.append(index)
            for block in step.get("blocks") or []:
                block_type = block.get("type")
                if block_type == "tool_call" and kind == STEP_ASSISTANT:
                    open_calls.add(str(block.get("id") or ""))
                elif block_type == "tool_result":
                    open_calls.discard(str(block.get("id") or ""))
        # The latest of them whose following steps reuse no id from before it.
        split = 0
        for index in reversed(candidates):
            before = {ident for ids in ids_by_step[:index] for ident in ids}
            if before.isdisjoint(ident for ids in ids_by_step[index:] for ident in ids):
                split = index
                break
        if split:
            self._head = self._head + canonical_steps(rest[:split])
            self._source = record[: cut + split]
            self._ids.update(ident for ids in ids_by_step[:split] for ident in ids)
            rest = rest[split:]
        return self._head + canonical_steps(rest)


def _expand(
    record: Sequence[Any],
    rows: List[Dict[str, Any]],
    *,
    include_context: bool,
    check: bool = True,
) -> bool:
    """Expand ``record`` into ``rows``, checking it against the stored shape as it goes.

    The shape: every entry and block is a mapping, every tool result answers a
    still-open call of the latest model response (once), no call is left open at
    the next response or at the end, and no result carries the legacy
    interrupted text. With ``check`` it returns ``False`` at the first violation
    (``rows`` is then partial and must be dropped); without, it expands whatever
    :func:`stored_record` produced.
    """
    pending: set[str] = set()
    answered: set[str] = set()
    for step in record:
        if check and (not isinstance(step, Mapping) or not isinstance(step.get("blocks"), list)):
            return False
        kind = step.get("kind")
        if check and kind == STEP_ASSISTANT and pending:
            return False
        if check and kind == STEP_TOOL_RESULT and not step["blocks"]:
            return False
        blocks: List[Dict[str, Any]] = []
        for block in step.get("blocks") or []:
            if check:
                if not isinstance(block, Mapping):
                    return False
                block_type = block.get("type")
                if kind == STEP_TOOL_RESULT:
                    call_id = str(block.get("id") or "")
                    if (
                        block_type != "tool_result"
                        or call_id not in pending
                        or call_id in answered
                        or (
                            block.get("state") == STATE_INTERRUPTED
                            and block.get("output") == _LEGACY_INTERRUPTED_OUTPUT
                        )
                    ):
                        return False
                    pending.discard(call_id)
                    answered.add(call_id)
                elif block_type == "tool_result":
                    return False
                elif block_type == "tool_call" and kind == STEP_ASSISTANT:
                    pending.add(str(block.get("id") or ""))
            blocks.append(dict(block))
        if kind == STEP_ASSISTANT:
            origin = {
                key: str(step[key]) for key in ("provider", "model", "protocol") if step.get(key)
            }
            if origin:
                for block in blocks:
                    if block.get("type") == "thinking":
                        block.update(origin)
            rows.append({"role": "assistant", "content": blocks})
        elif kind == STEP_TOOL_RESULT:
            if rows and rows[-1]["role"] == "tool":
                rows[-1]["content"].extend(blocks)
            else:
                rows.append({"role": "tool", "content": blocks})
        elif kind == STEP_CONTEXT:
            if include_context:
                rows.append(_context_row(step, blocks))
        else:
            raise ValueError(f"unknown model step kind {kind!r}")
    return not pending


def stored_record(record: Sequence[Any]) -> List[Dict[str, Any]]:
    """Any record, old or new, in the shape it is stored in.

    Entries that are not mappings are dropped (replay could never read them);
    the legacy interrupted text becomes the unknown-outcome result in place,
    keeping the block where it was recorded so :func:`canonical_steps` orders it
    like any other result. Pure: the input is not changed.
    """
    steps = []
    for step in record:
        if not isinstance(step, Mapping):
            continue
        blocks = []
        for block in step.get("blocks") or []:
            if not isinstance(block, Mapping):
                continue
            if (
                block.get("type") == "tool_result"
                and block.get("state") == STATE_INTERRUPTED
                and block.get("output") == _LEGACY_INTERRUPTED_OUTPUT
            ):
                block = {**block, **unknown_outcome_result(block.get("id"), block.get("name"))}
            blocks.append(block)
        steps.append({**step, "blocks": blocks})
    return canonical_steps(steps)


def replace_final_text(steps: List[Dict[str, Any]], text: str) -> List[Dict[str, Any]]:
    """The visible answer was rewritten after the fact; the record follows it.

    Only the text of the last model response changes. Reasoning and tool calls
    stay as produced, so the step keeps its shape and its protocol pairing.
    """
    for step in reversed(steps):
        if step.get("kind") != STEP_ASSISTANT:
            continue
        kept = [b for b in step.get("blocks") or [] if b.get("type") != "text"]
        insert_at = len(kept)
        for index, block in enumerate(kept):
            if block.get("type") == "tool_call":
                insert_at = index
                break
        if text:
            kept.insert(insert_at, {"type": "text", "text": text})
        step["blocks"] = kept
        return steps
    if text:
        steps.append(
            record_assistant_step(
                [{"type": "text", "text": text}], provider="", model="", protocol=""
            )
        )
    return steps


def _append_cancel_marker(blocks: List[Dict[str, Any]]) -> None:
    """Mark a turn the user stopped so the next turn does not read it as finished."""
    if blocks and blocks[-1].get("type") == "text":
        text = str(blocks[-1].get("text") or "")
        blocks[-1]["text"] = (
            f"{text}\n\n{_CANCELLED_TURN_MARKER}" if text else _CANCELLED_TURN_MARKER
        )
    else:
        blocks.append({"type": "text", "text": _CANCELLED_TURN_MARKER})


def replay_rows(
    steps: Sequence[Mapping[str, Any]],
    *,
    cancelled: bool = False,
    include_context: bool = True,
) -> List[Dict[str, Any]]:
    """Expand one stored record into the model-facing rows of its assistant message.

    A record in the stored shape (what :func:`stored_record` makes of it) is
    expanded as is, checked in the same pass; any other record (a row stored before the shape
    rule and not migrated yet, or one a writer stored with an open call) is
    rebuilt with :func:`stored_record` first, so the rows never carry a call
    without its result. Assistant steps become assistant rows
    with their blocks verbatim, reasoning stamped with the provider that produced
    it; tool results become ``role="tool"`` carrier rows (``dict_to_msg`` maps
    that to the assistant role AgentScope requires). Each block is copied once,
    so replay never changes the stored record.
    """
    rows: List[Dict[str, Any]] = []
    if not _expand(steps, rows, include_context=include_context):
        rows = []
        _expand(stored_record(steps), rows, include_context=include_context, check=False)
    if cancelled:
        if not rows or rows[-1]["role"] != "assistant":
            rows.append({"role": "assistant", "content": []})
        _append_cancel_marker(rows[-1]["content"])
    return rows


def assistant_row_replay(
    *,
    content: str,
    model_steps: Any,
    cancelled: bool = False,
    include_context: bool = True,
) -> List[Dict[str, Any]]:
    """Replay canonical steps, or the body of an unstructured text message."""
    if isinstance(model_steps, list) and model_steps:
        return replay_rows(model_steps, cancelled=cancelled, include_context=include_context)
    blocks = [{"type": "text", "text": content}] if content else []
    if cancelled:
        _append_cancel_marker(blocks)
    return [{"role": "assistant", "content": blocks}] if blocks else []


# ── Step structure of in-memory history ──────────────────────────────────────


def explode_history_rows(history: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Split accumulated assistant rows into one row per step.

    AgentScope extends one assistant message in place for a whole ReAct loop,
    so a live-context dump can hold think → call → result → think → answer in
    a single row. Compaction and replay reason about steps, so each such row
    is split on the same boundary the formatter flushes on: a step's own
    blocks form an assistant row, the results that answer it a tool row.
    """
    out: List[Dict[str, Any]] = []
    for row in history:
        role = str(row.get("role") or "user")
        content = row.get("content")
        if role != "assistant" or not isinstance(content, list):
            out.append(dict(row))
            continue
        blocks = [dict(b) for b in content if isinstance(b, Mapping)]
        if not any(b.get("type") == "tool_result" for b in blocks):
            out.append(dict(row))
            continue
        current: List[Dict[str, Any]] = []
        results: List[Dict[str, Any]] = []
        for block in blocks:
            if block.get("type") == "tool_result":
                results.append(block)
                continue
            if results:
                out.append({"role": "assistant", "content": current})
                out.append({"role": "tool", "content": results})
                current, results = [], []
            current.append(block)
        if current:
            out.append({"role": "assistant", "content": current})
        if results:
            out.append({"role": "tool", "content": results})
    return out


__all__ = [
    "BEFORE_INPUT_KEY",
    "STATE_INTERRUPTED",
    "STEP_ASSISTANT",
    "STEP_CONTEXT",
    "STEP_SCHEMA",
    "STEP_TOOL_RESULT",
    "assistant_row_replay",
    "canonical_steps",
    "explode_history_rows",
    "GrowingRecord",
    "record_assistant_step",
    "record_context_step",
    "record_tool_result_step",
    "replace_final_text",
    "replay_rows",
    "stored_record",
    "split_before_input",
    "unknown_outcome_result",
]

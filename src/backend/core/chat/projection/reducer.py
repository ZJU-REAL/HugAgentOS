"""Materialized live message owned by the ordered run event log.

This projection never reads the asynchronously persisted chat-history row.
Its offset advances only in the same transaction that appends its event.
"""


def new_projection(run_id):
    return {
        "run_id": run_id,
        "message_id": "",
        "started_at": None,
        "event_offset": 0,
        "blocks": [],
        "tools": [],
        "signals": {},
        "terminal": False,
        "history": [],
        "citations": [],
    }


def _text(state, kind, content):
    if not content:
        return
    blocks = state["blocks"]
    if blocks and blocks[-1]["kind"] == kind:
        blocks[-1] = {**blocks[-1], "content": blocks[-1]["content"] + content}
    else:
        blocks.append({"kind": kind, "content": content})


def _tool(state, event):
    tools = state["tools"]
    identity = str(event.get("tool_id") or "")
    index = next((i for i, t in enumerate(tools) if identity and t.get("id") == identity), -1)
    if index < 0:
        index = len(tools)
        tools.append(
            {
                "id": identity or None,
                "name": event.get("tool_name") or "",
                "displayName": event.get("tool_display_name"),
                "input": {},
                "status": "running",
                "timestamp": event.get("started_at") or event.get("server_ts"),
            }
        )
        state["blocks"].append({"kind": "tool", "index": index})
    else:
        tools[index] = dict(tools[index])
    return tools[index]


def _child(tool, event):
    steps = tool.setdefault("subSteps", [])
    kind = event.get("sub_type")
    tid = str(event.get("tool_id") or "")
    if kind in {"content", "thinking"}:
        if steps and steps[-1]["kind"] == kind:
            steps[-1]["text"] += str(event.get("delta") or "")
        else:
            steps.append({"kind": kind, "text": str(event.get("delta") or "")})
    elif kind in {"tool_call", "tool_call_start", "tool_call_delta", "tool_result"}:
        step = next(
            (s for s in steps if s["kind"] == "tool" and tid and s.get("toolId") == tid), None
        )
        if step is None:
            step = {
                "kind": "tool",
                "toolId": tid,
                "name": event.get("tool_name") or "",
                "status": "running",
            }
            steps.append(step)
        if kind == "tool_call":
            step["input"] = event.get("input", event.get("tool_args", {}))
        if kind == "tool_call_delta":
            step["inputText"] = step.get("inputText", "") + str(event.get("arguments_delta") or "")
        if kind == "tool_result":
            step.update(
                output=event.get("output", event.get("result")),
                status=event.get("status") or "success",
            )
    elif kind == "end":
        tool["status"] = (
            "interrupted"
            if event.get("status") == "cancelled"
            else "success" if event.get("ok") else "error"
        )
        for step in steps:
            if step["kind"] == "tool" and step.get("status") == "running":
                step["status"] = "interrupted"
    if event.get("agent_name"):
        tool["subagentName"] = event["agent_name"]


def _signal(state, event):
    kind = event.get("type", "")
    identity = event.get("request_id") or event.get("confirm_id") or event.get("tool_id") or ""
    scope = event.get("scope") or ""
    if kind == "ontology_activation":
        identity = f"{event.get('pack_id')}:{event.get('workflow_id')}"
    elif kind == "ontology_gate":
        identity = str(event.get("_offset"))
    elif kind == "subagent_event":
        identity = f"{event.get('parent_tool_id')}:{event.get('sub_type')}"
    key = f"{kind}:{scope}:{identity}"
    if kind == "user_question_resolved":
        state["signals"].pop(f"user_question::{identity}", None)
        return
    if kind in {"file_confirm", "design_pick"} and event.get("expired"):
        state["signals"].pop(key, None)
        return
    value = {
        **state["signals"].get(key, {}),
        **{k: v for k, v in event.items() if not k.startswith("_")},
    }
    for field in ("delta", "arguments_delta"):
        if field in event and key in state["signals"]:
            value[field] = str(state["signals"][key].get(field) or "") + str(event[field] or "")
    state["signals"][key] = value


def _run_started(state, event):
    fresh = new_projection(state["run_id"])
    fresh.update(message_id=event.get("message_id", ""), started_at=event.get("started_at"))
    return fresh


def _steer_applied(state, event):
    """Close the message so far into the history; what follows is a new message."""
    history = state["history"]
    if event.get("had_assistant_output"):
        previous_message = {k: v for k, v in state.items() if k != "history"}
        previous_message["terminal"] = True
        history.append({"role": "assistant", "state": previous_message})
    if event.get("message"):
        history.append(
            {
                "role": "user",
                "message_id": event.get("message_id"),
                "content": event["message"],
                "timestamp": event.get("server_ts"),
            }
        )
    fresh = new_projection(state["run_id"])
    fresh["history"] = history
    fresh.update(
        message_id=event.get("next_assistant_message_id") or "",
        started_at=event.get("server_ts"),
    )
    return fresh


def _answer_text(state, event):
    _text(state, "text", str(event.get("delta") or event.get("content") or event.get("text") or ""))


def _thinking(state, event):
    _text(state, "thinking", str(event.get("delta") or event.get("message") or ""))


def _answer_replaced(state, event):
    state["blocks"].append(
        {"kind": "answer", "content": str(event.get("content") or event.get("text") or "")}
    )


def _compaction(state, event):
    block = {"kind": "compaction", "progress": dict(event)}
    for index, existing in enumerate(state["blocks"]):
        if existing["kind"] == "compaction" and existing.get("progress", {}).get("id") == event.get(
            "id"
        ):
            state["blocks"][index] = block
            return
    state["blocks"].append(block)


def _tool_event(state, event):
    if event.get("scope") == "ontology_revision":
        _signal(state, event)
        return
    kind = event["type"]
    tool = _tool(state, event)
    if kind == "tool_call":
        tool["input"] = event.get("tool_args", {})
        tool.pop("inputText", None)
    elif kind == "tool_call_delta":
        tool["inputText"] = tool.get("inputText", "") + str(event.get("arguments_delta") or "")
    elif kind == "tool_result":
        tool.update(
            output=event.get("result"),
            status=event.get("status") or "success",
            durationMs=event.get("duration_ms"),
        )
        if tool["name"] == "choose_design":
            state["signals"] = {
                k: v for k, v in state["signals"].items() if v.get("type") != "design_pick"
            }


def _subagent_event(state, event):
    if event.get("scope") == "ontology_revision" or event.get("sub_type") == "job_progress":
        _signal(state, event)
        return
    for index, tool in enumerate(state["tools"]):
        if tool.get("id") == event.get("parent_tool_id"):
            parent = dict(tool)
            parent["subSteps"] = [dict(step) for step in parent.get("subSteps", [])]
            state["tools"][index] = parent
            _child(parent, event)
            return


def _ended(state, event):
    if event.get("scope") == "ontology_revision":
        _signal(state, event)
        return
    state["terminal"] = True


# Any other event is run-level state (:func:`_signal`): its latest value, not a replay.
# Controls consume it once when a fresh subscription installs the snapshot. A handler may
# return the state that replaces the current one.
_REDUCERS = {
    "run_started": _run_started,
    "steer_applied": _steer_applied,
    "content": _answer_text,
    "ai_message": _answer_text,
    "text": _answer_text,
    "delta": _answer_text,
    "compaction_progress": _compaction,
    "thinking": _thinking,
    "content_replace": _answer_replaced,
    "tool_call_start": _tool_event,
    "tool_call_delta": _tool_event,
    "tool_call": _tool_event,
    "tool_result": _tool_event,
    "subagent_event": _subagent_event,
    "__terminal__": _ended,
}


def fold_projection(previous, event):
    """Copy-on-write: concurrent appenders never mutate a published base.

    The lists are copied here; a block or tool is copied where it is changed, so an
    event costs the same whatever the number of cards the run already has.
    """
    state = {
        **previous,
        "blocks": list(previous["blocks"]),
        "tools": list(previous["tools"]),
        "signals": dict(previous["signals"]),
        "history": list(previous["history"]),
        "citations": list(previous.get("citations", [])),
    }
    state = _REDUCERS.get(event.get("type"), _signal)(state, event) or state
    for citation in event.get("citations") or []:
        if citation not in state["citations"]:
            state["citations"].append(citation)
    state["last_event_ts"] = event.get("server_ts") or state.get("last_event_ts")
    state["event_offset"] = int(event.get("_offset") or 0)
    return state

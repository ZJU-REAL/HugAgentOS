"""The pin reminder and finish fallback only count files this run's tool calls returned."""

import json
from types import SimpleNamespace

from core.llm.context.workspace_hooks import WorkspacePinHook


def _tool(hook, file_id, name="sandbox_get_artifact"):
    output = json.dumps({"file_id": file_id, "name": f"{file_id}.docx"})
    hook.observe_tool(SimpleNamespace(operation_name=name, data={
        "tool_result": {"state": "success", "content": [{"type": "text", "text": output}]},
    }))


def _reason(hook, context=(), pinned=()):
    return hook(SimpleNamespace(operation_name="agent_reasoning", data={
        "context": list(context), "runtime": {"pinned_file_ids": list(pinned)},
    }))


def _finish(hook, pinned=(), agent_pinned=False):
    return hook.finish(SimpleNamespace(data={"runtime": {
        "pinned_file_ids": list(pinned), "agent_pinned": agent_pinned,
    }}))


def _reminder(decision):
    return " ".join(item["content"] for item in (decision.patch or {}).get("context_items") or ())


def _run():
    hook = WorkspacePinHook()
    hook.reset(None)
    return hook


def test_replayed_tool_results_from_earlier_turns_are_not_counted():
    hook = _run()
    history = [{"role": "user", "content": [{
        "type": "tool_result", "id": "call_0", "name": "sandbox_get_artifact",
        "output": json.dumps({"file_id": "fid_old"}),
    }]}]
    assert _reminder(_reason(hook, history)) == ""
    _tool(hook, "fid_new")
    reminder = _reminder(_reason(hook, history))
    assert "fid_new" in reminder and "fid_old" not in reminder
    assert _finish(hook).patch["pin_file_ids"] == ("fid_new",)


def test_text_only_run_pins_nothing():
    hook = _run()
    _reason(hook)
    assert not _finish(hook).patch


def test_pin_tool_output_is_not_collected():
    hook = _run()
    _tool(hook, "fid_a", name="pin_to_workspace")
    assert not _finish(hook).patch


def test_agent_pin_keeps_its_selection():
    hook = _run()
    _tool(hook, "fid_draft")
    _tool(hook, "fid_final")
    assert not _finish(hook, pinned=["fid_final"], agent_pinned=True).patch


def test_automatic_pins_do_not_disable_the_fallback():
    """A Write auto-pin (or a sub-agent's pin) is not the agent choosing its deliverables."""
    hook = _run()
    _tool(hook, "fid_md", name="Write")
    _tool(hook, "fid_xlsx")
    assert _finish(hook, pinned=["fid_md"]).patch["pin_file_ids"] == ("fid_xlsx",)


def test_reset_starts_the_next_run_empty():
    hook = _run()
    _tool(hook, "fid_a")
    hook.reset(None)
    assert not _finish(hook).patch

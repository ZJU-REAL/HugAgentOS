"""Derived UI data only; model replay and tool expansion retain the original."""

from core.foundation.infra.text.text_bounds import bound_result_for_history


def tool_call_for_history(item):
    """One card's history projection (see :func:`tool_calls_for_history`)."""
    if not isinstance(item, dict) or "result" not in item:
        return item
    bounded, clipped = bound_result_for_history(item["result"])
    return {**item, "result": bounded, "result_truncated": True} if clipped else item


def tool_calls_for_history(raw):
    if not isinstance(raw, list):
        return raw
    return [tool_call_for_history(item) for item in raw]


def display_default(context):
    # Inserts only, ORM and Core/bulk alike; see ``refresh_tool_calls_display`` for updates.
    return tool_calls_for_history(context.get_current_parameters().get("tool_calls"))

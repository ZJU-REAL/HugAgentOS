"""Automation installation; existing scheduler enablement remains authoritative."""
from features.automation.constants import RECEIPT_TOOLS, TOOLS
NAME = "automation"


def register_schema():
    from core.foundation.harness.registry.extension_points import register_schema_lifecycle
    from features.automation.schema import initialize_schema
    register_schema_lifecycle(NAME, initialize_schema)


def setup():
    register_schema()
    return True


def register_tools():
    from core.foundation.harness.registry.reading import register_task_history
    from features.automation.task_history import list_task_history
    register_task_history(list_task_history)


def register_gateway_contributions():
    from core.foundation.harness.registry.gateway_tools import ToolOperations, register_tool_operations
    from features.automation import remote_effect, tool_routing
    register_tool_operations("automation", ToolOperations(
        receipt_tools=RECEIPT_TOOLS,
        prepare_arguments=lambda name, args, user, chat: (tool_routing.creation_arguments(args, user, chat)
                                                        if name == "create_scheduled_task" else args),
        local_tools=frozenset(TOOLS),
        bind=lambda *args: remote_effect.bind_remote_effect(*args),
        lookup=lambda *args: remote_effect.lookup_remote_receipt(*args),
        remember=lambda *args: remote_effect.remember_remote_call(*args),
        dispatch_local=lambda *args, **kwargs: tool_routing.local_automation_result(*args, **kwargs),
    ))

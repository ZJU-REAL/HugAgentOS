"""Reserved execution policy installed by the evaluation host."""
from __future__ import annotations
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot(
    "policy", error="Reserved evaluation execution is not installed", error_type=ValueError
)
registration_state = _slot.accessor()
register_evaluation_policy = _slot.register
require_policy = _slot.require
evaluation_user_agent = _slot.forward("project_agent")
current_path_rules = _slot.forward("current_paths", default=None)
register_evaluation_tools = _slot.forward("register_tools")


def is_evaluation_session(value):
    return isinstance(value, str) and value.startswith("eval_")


def apply_evaluation_scope(context):
    if _slot.get() is None:
        if any(is_evaluation_session(context.get(k)) for k in ("chat_id", "sandbox_session_id")):
            require_policy()
        return context
    return _slot.get().apply_context(context)


def parse_evaluation_scope(**identity):
    if _slot.get() is None and not any(
        is_evaluation_session(identity.get(k)) for k in ("chat_id", "session_id")
    ):
        return None
    return require_policy().parse_scope(**identity)


async def authorize(request, user_id, *, agent_scoped=False):
    if not is_evaluation_session(request.chat_id):
        return
    await require_policy().authorize(request, user_id, agent_scoped=agent_scoped)

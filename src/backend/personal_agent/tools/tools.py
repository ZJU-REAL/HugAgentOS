"""Explicit Personal Agent tool surface; all targets derive from authenticated task."""
from core.agent.assembly.tools.definitions import function_tool

from personal_agent.tasks.guards import owned_task
from personal_agent.tools.responses import response

from agentscope.tool._response import ToolChunk
from core.foundation.db.engine import SessionLocal
from sqlalchemy import select
from core.foundation.db.models import ChatMessage

from personal_agent.models import PersonalAgent, PersonalWorkItem
from core.foundation.db.threads import off_loop
from personal_agent.constants import PROACTIVE_OUTPUT_CHARS, SESSION_OUTPUT_CHARS
from personal_agent.tools.task_files import build_file_tools

def register_personal_tools(toolkit, request, loader=None):
    ident, uid = request.profile_ref, str(request.current_user_id)
    from personal_agent.scheduling.schedules import is_proactive, is_unattended_run, listing
    from personal_agent.identity.capabilities import runtime_config
    with SessionLocal() as db:
        task = db.get(PersonalWorkItem, ident)
        agent = db.get(PersonalAgent, task.agent_id)
        # What the user still grants this run: the plugins load_plugin may load.
        agent_id, grants = agent.id, runtime_config(db, uid, dict(agent.config or {}))
        scheduled = is_unattended_run(task)
        # Nobody is there during a proactive check: the file tools write drafts only,
        # and the tools that reach other people, the user's computer or the memory are not registered.
        # The run after a follow-up from the user is an ordinary one again.
        proactive = is_proactive(task)
        # The tools of a core run act only for the Assignment the run was built for.
        from personal_agent.tasks.execution import bind
        if getattr(request, "run_id", None) and task.status == "running": bind(task)

    @off_loop
    def pa_task_status() -> ToolChunk:
        """Read this task's latest user updates and pending actions."""
        state = owned_task(ident, uid, allow_pending=True)
        with SessionLocal() as db:
            task = db.get(PersonalWorkItem, ident)
            from personal_agent.conversation.associations import instructions
            return response({"goal": task.goal,
                "updates": instructions(db, state["chat"], ident, 100), "checkpoint": task.checkpoint})

    pa_read_file, pa_write_file, pa_edit_file = build_file_tools(ident, uid, agent_id, proactive)

    @off_loop
    def pa_memory_search(query: str) -> ToolChunk:
        """Search the memory wiki and the daily records (journal/) for words: pages whose name,
        description or aliases match, matching page lines and journal lines. Search before you
        create a memory page, and update the page that exists."""
        state = owned_task(ident, uid)
        from personal_agent.memory.search import search
        return response(search(state["agent_id"], query[:200], used=True))

    @off_loop
    def pa_history_search(query: str, limit: int = 20):
        """Retrieve earlier final replies from the owner's one lifelong conversation."""
        state = owned_task(ident, uid)
        with SessionLocal() as db:
            rows = db.scalars(select(ChatMessage).where(ChatMessage.chat_id == state["chat"],
                ChatMessage.role.in_(["user", "assistant"]), ChatMessage.content.ilike("%" + query[:200] + "%"))
                .order_by(ChatMessage.chat_seq.desc()).limit(max(1, min(50, limit)))).all()
            from personal_agent.conversation.router.kinds import speaker_role
            return response([{"seq": m.chat_seq, "role": speaker_role(m), "content": m.content[:4000]} for m in rows])

    from contextlib import contextmanager
    from personal_agent.tools._shared import build_schedule_tools, build_set_name_tool

    @contextmanager
    def _owned_session():
        owned_task(ident, uid)
        with SessionLocal() as db:
            yield db

    pa_set_name = build_set_name_tool(uid, _owned_session)
    pa_schedule_create, pa_schedule_list, pa_schedule_update, pa_schedule_delete = build_schedule_tools(
        uid, _owned_session, lambda: listing(owned_task(ident, uid)["config"])
    )

    # A scheduled run does its work now. Without these tools it cannot schedule itself again.
    managing = () if scheduled else (pa_schedule_create, pa_schedule_update, pa_schedule_delete)
    # pa_set_name rewrites IDENTITY.md, a persona file.
    naming = () if proactive else (pa_set_name,)
    for fn in (pa_task_status, pa_read_file, pa_write_file, pa_edit_file, pa_memory_search, pa_history_search,
               *naming, pa_schedule_list, *managing):
        toolkit.append(function_tool(fn))
    from personal_agent.worker.tools import register_bash, register_report
    register_report(toolkit, ident, uid)
    register_bash(toolkit, request, loader, ident, uid)
    from personal_agent.tools.plugins import register_load_plugin
    register_load_plugin(toolkit, request, agent_id, grants, ident, uid)
    from personal_agent.delivery.delivery import build as delivery_tool
    # What a proactive check produces reaches the user as the one summary, not as delivered files.
    if not proactive: toolkit.append(function_tool(delivery_tool(ident, uid)))
    # The user's HugAgentOS sessions; writes wait for the user's approval.
    from personal_agent.sessions.session_tool import build as session_tool
    toolkit.append(function_tool(session_tool(uid, ident, PROACTIVE_OUTPUT_CHARS if proactive else SESSION_OUTPUT_CHARS)))
    from personal_agent.tools.email import register_email_tools
    from personal_agent.computer.computer import register_computer_tools
    register_email_tools(toolkit, ident, uid)
    if not proactive: register_computer_tools(toolkit, ident, uid)

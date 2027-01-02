"""Tools of the agent's own turn: delegate to tasks, read them, remember, schedule.

Work with external effects (Bash, files, email, the computer, writes to the user's
HugAgentOS) belongs to tasks; a turn may only read the user's HugAgentOS sessions.
What each tool may do is checked at every call (front_access.TurnAccess); which tools a
turn gets at all follows from its Grants.
"""
from contextlib import contextmanager

from agentscope.tool._response import ToolChunk
from sqlalchemy import select

from core.foundation.db.models import ChatMessage
from core.foundation.db.threads import off_loop
from core.agent.assembly.tools.definitions import function_tool
from personal_agent.constants import EVENT_ROLE
from personal_agent.models import PersonalAgent
from personal_agent.tools.front_access import TurnAccess
from personal_agent.tools.front_memory import build_memory_tools
from personal_agent.tools.front_tasks import build_task_tools
from personal_agent.tools.responses import response


def register_front_tools(toolkit, request, loader=None):
    from personal_agent.conversation.router import kinds
    from personal_agent.conversation.router.turn import current_turn
    from personal_agent.scheduling.schedules import listing
    ident, uid = request.profile_ref, str(request.current_user_id)
    access = TurnAccess(ident, uid)
    turn, checked, attended = access.turn, access.checked, access.attended
    pa_task_create, pa_task_update, pa_task_control, pa_task_get = build_task_tools(access)
    pa_memory_read, pa_memory_search, pa_memory_edit, pa_memory_write = build_memory_tools(access)

    @off_loop
    def pa_history_search(query: str, limit: int = 10) -> ToolChunk:
        """Search earlier messages and task results of this conversation."""
        current = turn()
        with checked(current) as db:
            rows = db.scalars(select(ChatMessage).where(ChatMessage.chat_id == current.chat_id,
                ChatMessage.role.in_(["user", "assistant", EVENT_ROLE]), ChatMessage.content.ilike("%" + query[:200] + "%"))
                .order_by(ChatMessage.chat_seq.desc()).limit(max(1, min(30, limit)))).all()
            return response([{"role": kinds.speaker_role(m), "at": m.created_at, "content": m.content[:3000]} for m in rows])

    from personal_agent.tools._shared import build_schedule_tools, build_set_name_tool

    @contextmanager
    def _attended_session():
        attended()
        with checked(turn()) as db:
            yield db

    def _list_schedules():
        with checked(turn()) as db:
            return listing(db.scalar(select(PersonalAgent.config).where(PersonalAgent.user_id == uid)))

    pa_set_name = build_set_name_tool(uid, _attended_session)
    pa_schedule_create, pa_schedule_list, pa_schedule_update, pa_schedule_delete = build_schedule_tools(
        uid, lambda: checked(turn(changes_tasks=True)), _list_schedules
    )

    @off_loop
    def pa_stay_quiet(reason: str) -> ToolChunk:
        """Send nothing to the user for this scheduled result or proactive check, because it has nothing new or noteworthy."""
        state = turn()
        # Only a scheduled result or a proactive check may end without telling the user. A requested
        # result is always reported, and a user's message always answered, also when they share the turn.
        if not state.grants.quiet:
            if state.messages: raise PermissionError("The user wrote in this turn; answer them")
            raise PermissionError("A requested task result must be reported to the user")
        with checked(state): state.quiet = True
        return response({"quiet": True, "next": "Stop now. Do not write a message."})

    @off_loop
    def pa_proactive_dismiss(refs: list[str] | None = None) -> ToolChunk:
        """Stop raising one matter that a proactive message told the user about, when the user says they do
        not want to hear of that matter again. Call it without refs to list the matters told lately (ref,
        title, what was said, date); then call it with the ref of each matter the user means. A whole kind
        of matter is not dismissed here: change its item in HEARTBEAT.md instead."""
        from personal_agent.scheduling import proactive_told
        # Only the user says what not to raise again: a result or a check cannot silence a matter.
        state = turn(changes_tasks=True)
        if refs:
            with checked(state): pass
            done = proactive_told.dismiss_told(state.agent_id, refs)
            if not done: raise ValueError("No told matter has this ref; call the tool without refs to list them")
            return response({"dismissed": done})
        with checked(state) as db:
            agent = db.get(PersonalAgent, state.agent_id)
            said = {}
            for extra in db.scalars(select(ChatMessage.extra_data).where(ChatMessage.chat_id == agent.chat_id, ChatMessage.role == "assistant")
                                    .order_by(ChatMessage.chat_seq.desc()).limit(200)):
                for item in (extra or {}).get("proactive_refs") or []: said.setdefault(item["ref"], item["text"])
            listed = []
            for item in proactive_told.told_list(agent.config)[:40]:
                # A tag is kept as the model wrote it, sometimes only the id that the matter's ref carries.
                text = next((text for ref, text in said.items() if ref == item["ref"] or ref in item["ref"].split(":")), None)
                listed.append({"ref": item["ref"], "title": item.get("title"), "said": text, "told": item["at"], "dismissed": item["dismissed"]})
            return response({"told": listed})

    state = current_turn.get()
    if state is not None and state.id == ident and state.grants.readonly:
        # A proactive check reads and may start one task. It never changes the user's tasks or schedules, and
        # it writes no memory, persona file or list: nobody is there, and what it read is not the user's word.
        tools = [pa_task_create, pa_task_get, pa_history_search, pa_memory_read, pa_memory_search, pa_schedule_list, pa_stay_quiet]
    elif state is not None and state.id == ident and state.grants.unattended:
        # The result of a proactive task, with nobody there: as an ordinary turn, without the tools that
        # write memory, persona or the list. Its other task and schedule tools refuse when called.
        tools = [pa_task_create, pa_task_update, pa_task_control, pa_task_get, pa_history_search, pa_memory_read, pa_memory_search,
            pa_schedule_create, pa_schedule_list, pa_schedule_update, pa_schedule_delete, pa_stay_quiet]
    else:
        # The same tools every turn keep the prompt cache warm; pa_stay_quiet checks the turn when called.
        tools = [pa_task_create, pa_task_update, pa_task_control, pa_task_get, pa_history_search, pa_memory_read, pa_memory_search, pa_memory_edit,
            pa_memory_write, pa_set_name, pa_schedule_create, pa_schedule_list, pa_schedule_update, pa_schedule_delete, pa_stay_quiet,
            pa_proactive_dismiss]
    # The user's HugAgentOS projects, chats and runs: reads only in a conversation turn.
    from personal_agent.sessions.session_tool import build as session_tool
    tools.append(session_tool(uid))
    for fn in tools: toolkit.append(function_tool(fn))

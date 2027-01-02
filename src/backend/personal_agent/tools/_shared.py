"""Shared tool factories used by both task tools and front conversation turn tools."""

from __future__ import annotations

from typing import Callable

from agentscope.tool._response import ToolChunk
from core.foundation.db.threads import off_loop
from personal_agent.tools.responses import response


def build_schedule_tools(
    uid: str,
    mutate_session: Callable,
    list_fn: Callable[[], object],
):
    """Build the four ``pa_schedule_*`` tools backed by caller-provided lease/session guards."""

    @off_loop
    def pa_schedule_create(
        title: str, instruction: str, cron: str = "", run_at: str = "", timezone: str = ""
    ) -> ToolChunk:
        """Create a scheduled task that runs later as a new task. Use cron (five fields, local time) for repeats,
        for example "0 8 * * *" for 08:00 every day or "*/30 * * * *" for every 30 minutes (at least ten minutes apart), or run_at (ISO local time) for one time. timezone defaults to the user's."""
        from personal_agent.scheduling.schedules import create

        with mutate_session() as db:
            return response(create(db, uid, title, instruction, cron, run_at, timezone))

    @off_loop
    def pa_schedule_list() -> ToolChunk:
        """List the user's scheduled tasks and their next run times."""
        return response(list_fn())

    @off_loop
    def pa_schedule_update(
        schedule_id: str,
        title: str | None = None,
        instruction: str | None = None,
        cron: str | None = None,
        run_at: str | None = None,
        timezone: str | None = None,
        enabled: bool | None = None,
    ) -> ToolChunk:
        """Edit an existing schedule in place. List schedules first to identify it. Omit unchanged fields;
        use enabled=false to pause. Give cron for repeats or run_at for a one-time ISO local time."""
        from personal_agent.scheduling.schedules import update_schedule

        patch = {
            k: v
            for k, v in {
                "title": title,
                "instruction": instruction,
                "cron": cron,
                "run_at": run_at,
                "timezone": timezone,
                "enabled": enabled,
            }.items()
            if v is not None
        }
        with mutate_session() as db:
            return response(update_schedule(db, uid, schedule_id, patch))

    @off_loop
    def pa_schedule_delete(schedule_id: str) -> ToolChunk:
        """Delete one scheduled task when the user asks to stop it."""
        from personal_agent.scheduling.schedules import delete

        with mutate_session() as db:
            return response(delete(db, uid, schedule_id))

    return pa_schedule_create, pa_schedule_list, pa_schedule_update, pa_schedule_delete


def build_set_name_tool(uid: str, open_session: Callable):
    @off_loop
    def pa_set_name(name: str) -> ToolChunk:
        """Change your own name when the user asks for a new one. Updates settings, IDENTITY.md and the name shown in the app."""
        from personal_agent.context import AgentContext

        with open_session() as db:
            view = AgentContext(db, uid).identity.configure({"name": name})
        return response({"name": view["config"]["name"]})

    return pa_set_name

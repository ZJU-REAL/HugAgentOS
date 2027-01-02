"""Personal Agent module registration (see ``core.foundation.harness.registry``).

Everything Personal Agent adds to the running system is registered here. With
``PERSONAL_AGENT_ENABLED`` off nothing is registered: no routes, no background
worker, no channel routing, no dedicated agent profile and no prompt kind.
"""

import asyncio

from core.foundation.config.personal_agent_settings import personal_agent_settings
from core.foundation.harness.registry import AgentProfile, register_account_capability, register_agent_profile, register_channel_route, register_lifecycle, register_router, register_sandbox_route

from personal_agent.constants import CAPABILITY, FRONT_PROFILE, MODULE_NAME, PROMPT_KIND

# The extension registry reads module.NAME (core.foundation.harness.registry.load_extensions).
NAME = MODULE_NAME

def env_enabled() -> bool:
    return personal_agent_settings().enabled

async def _system_prompt(request) -> str:
    # Fixed platform rules plus the agent's workspace persona files (SOUL.md, USER.md, ...).
    from personal_agent.workspace.prompting import task_system_prompt

    return await asyncio.to_thread(task_system_prompt, request.profile_ref)

async def _front_prompt(request) -> str:
    # The agent's own turn: conversation rules and persona files. The per-turn context follows the message.
    from personal_agent.conversation.router.context import system_prompt

    return await asyncio.to_thread(system_prompt, request.profile_ref)

def _register_front_tools(toolkit, request, loader=None) -> None:
    from personal_agent.tools.front_tools import register_front_tools

    register_front_tools(toolkit, request, loader=loader)

def _register_tools(toolkit, request, loader=None) -> None:
    from personal_agent.tools.tools import register_personal_tools

    register_personal_tools(toolkit, request, loader=loader)

def _hooks(request) -> list:
    from personal_agent.computer.screenshot_pruning import screenshot_pruning_hook
    from core.foundation.db.engine import SessionLocal
    from personal_agent.models import PersonalWorkItem
    from personal_agent.telemetry import hooks as telemetry_hooks
    with SessionLocal() as db:
        task = db.get(PersonalWorkItem, request.profile_ref)
        # Telemetry is kept per Assignment: the task's run_id while it runs.
        assignment = task.run_id if task is not None and task.status == "running" else None
    return [screenshot_pruning_hook(), *(telemetry_hooks(request.profile_ref, assignment) if assignment else [])]


def _steering(request):
    # A task's Worker: issued tool calls (a long Bash) finish; every update that arrived
    # meanwhile enters together at the next reasoning boundary.
    from core.chat.steering.hook import SteeringHook
    return SteeringHook(interrupt_tools=False, take_batch=True)


# The Worker's tools: its own pa_* tools, core's managed commands and load_plugin (tools/plugins.py).
WORKER_TOOLS = {"Bash", "write_stdin", "list_processes", "load_plugin"}

def _front_steering(request):
    # New input of the conversation joins the running turn between model calls (see router/steering.py).
    from personal_agent.conversation.router.turn import current_turn
    turn = current_turn.get()
    return turn.steering.hook() if turn is not None and turn.id == request.profile_ref and turn.steering else None

def _handles_channel(db, conn) -> bool:
    from personal_agent.channels.channel_bridge import handled_by_agent

    return handled_by_agent(db, conn)

async def _admit_channel(conn, msg, adapter) -> None:
    from personal_agent.channels.channel_bridge import admit_inbound

    await admit_inbound(conn, msg, adapter)

def _sandbox_provider():
    from personal_agent.computer.sandbox import get_personal_sandbox_provider

    return get_personal_sandbox_provider()

async def _start() -> None:
    from personal_agent import capability_sync
    from personal_agent.worker.executor import start_worker

    await start_worker()
    capability_sync.start()

async def _stop() -> None:
    from personal_agent.worker.executor import stop_worker

    await stop_worker()

def register_profiles() -> None:
    register_agent_profile(
        MODULE_NAME,
        AgentProfile(
            system_prompt=_system_prompt,
            register_tools=_register_tools,
            hooks=_hooks,
            steering=_steering,
            tool_filter=lambda name: name.startswith("pa_") or name in WORKER_TOOLS,
            inherit_default_mcps=False,
            unbounded_turns=True,
            # Skills are workspace files: listed in the task prompt, read with pa_read_file or Bash.
            native_skill_prompt=False,
        ),
    )
    # The agent's turn in the main conversation: it answers or delegates to tasks.
    register_agent_profile(
        FRONT_PROFILE,
        AgentProfile(
            system_prompt=_front_prompt,
            register_tools=_register_front_tools,
            steering=_front_steering,
            tool_filter=lambda name: name.startswith("pa_"),
            inherit_default_mcps=False,
            unbounded_turns=True,
        ),
    )

def setup() -> bool:
    if not env_enabled():
        return False
    from core.agent.prompt_pool.kinds import register_kind
    from personal_agent import access
    from personal_agent.api.agent import router as agent_router
    from personal_agent.api.sessions import router as sessions_router

    from personal_agent.workspace.prompting import prompt_spec

    register_account_capability(CAPABILITY, access.visible)
    register_profiles()
    # Platform rules and workspace templates are edited in Config -> prompt management.
    register_kind(PROMPT_KIND, prompt_spec())
    register_sandbox_route("pa_box_", _sandbox_provider)
    register_channel_route(_handles_channel, _admit_channel)
    register_lifecycle(_start, _stop)
    # Skills and plugins reach the workspace through the capability sync; tasks only read them.
    from personal_agent.capability_sync import install as install_capability_sync
    install_capability_sync()
    # The claim loops and open pages hear about committed changes instead of polling for them.
    import personal_agent.claim_signals  # noqa: F401 - registers the commit hooks
    import personal_agent.conversation.live  # noqa: F401 - registers the commit hooks
    register_router(sessions_router)
    register_router(agent_router)
    return True

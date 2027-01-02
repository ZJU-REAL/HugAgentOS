"""The file tools of a background task: read, write and edit under /workspace.

Memory and persona files are read and written on the host, through the memory store and its write log;
everything else goes through the task's own computer. Files the platform writes are read-only."""

import asyncio

import personal_agent.workspace.files as _pa_files
from agentscope.tool._response import ToolChunk
from core.foundation.db.engine import SessionLocal
from core.foundation.db.threads import run_db
from personal_agent.computer.sandbox import get_personal_sandbox_provider
from personal_agent.constants import DREAMS_FILE, JOURNAL_DIR, WRITER_ONLINE
from personal_agent.identity.capabilities import platform_synced
from personal_agent.memory import store
from personal_agent.memory.sources import for_task
from personal_agent.models import PersonalAgent, PersonalWorkItem
from personal_agent.tasks.guards import owned_task
from personal_agent.tools.responses import response
from personal_agent.workspace.paths import workspace_path


def build_file_tools(ident, uid, agent_id, proactive):
    """(pa_read_file, pa_write_file, pa_edit_file) of one run of task ident. A proactive one writes drafts only."""
    from personal_agent.scheduling.proactive_tasks import draft_path

    # Paths read or written in this run. An edit needs the current content first.
    known = set()
    versions = {}

    def hosted(target):
        """Persona and memory files are read and written on the host, never through the sandbox."""
        rel = _pa_files.relative(target)
        return _pa_files.editable(rel) or store.is_memory(rel)

    def platform_only(target):
        """journal/ and DREAMS.md are written by the platform: Dreaming reads the journal as its queue.
        Synced skills and plugins are replaced by the capability sync."""
        rel = _pa_files.relative(target)
        if rel.split("/")[0] == JOURNAL_DIR or rel == DREAMS_FILE:
            raise PermissionError(rel + " 由平台写入，只能读")
        if platform_synced(agent_id, rel):
            raise PermissionError(
                rel
                + " 由平台同步，只能读；要改就把技能复制到 /workspace/skills/ 下一个新名字的目录再改"
            )

    def remember(target, content, expected):
        """Save a memory file through the store as this task (writer ONLINE, source task-<id>)."""
        with SessionLocal() as db:
            task = db.get(PersonalWorkItem, ident)
            data = store.write(
                db,
                db.get(PersonalAgent, task.agent_id),
                target,
                content,
                expected,
                writer=WRITER_ONLINE,
                source_id=for_task(task),
            )
            data.pop("version")
            db.commit()
        versions[target] = data["etag"]
        return data

    async def pa_read_file(path: str) -> ToolChunk:
        """Read UTF-8 text from the dedicated cloud workspace, with a bounded result. Memory pages,
        USER.md, MEMORY.md and the persona files are read from the workspace itself."""
        state = await run_db(owned_task, ident, uid)
        target = workspace_path(path)
        if hosted(target):
            data = await run_db(_pa_files.read_file, state["agent_id"], target)
            versions[target] = data["etag"]
            known.add(target)
            from personal_agent.memory import usage

            await asyncio.to_thread(usage.touch, state["agent_id"], [target])
            return response(
                {"path": path, "content": data["content"], "truncated": data["truncated"]}
            )
        content = await get_personal_sandbox_provider().get_file(state["box"], target, user_id=uid)
        if len(content) > 2 * 1024 * 1024:
            raise ValueError("Use Bash to inspect a large file")
        known.add(workspace_path(path))
        return response({"path": path, "content": content.decode("utf-8")[:50000]})

    async def pa_write_file(path: str, content: str) -> ToolChunk:
        """Write a task file in the dedicated workspace; does not write to MySpace. A memory page
        (memory/<type>-<name>.md) is checked and versioned: search for it with pa_memory_search first,
        read it before replacing it, and end each fact line with [src: <本轮来源 id> | as-of: <YYYY-MM-DD>].
        """
        state = await run_db(owned_task, ident, uid)
        if len(content.encode()) > 2 * 1024 * 1024:
            raise ValueError("File too large")
        target = draft_path(path) if proactive else workspace_path(path)
        if store.is_memory(_pa_files.relative(target)):
            await asyncio.to_thread(remember, target, content, versions.get(target, ""))
        elif _pa_files.editable(_pa_files.relative(target)):
            data = await run_db(
                _pa_files.write_file, state["agent_id"], target, content, versions.get(target, "")
            )
            versions[target] = data["etag"]
        else:
            await run_db(platform_only, target)
            await get_personal_sandbox_provider().put_file(
                state["box"], target, content, user_id=uid
            )
        known.add(workspace_path(path))
        return response({"path": path, "saved": True})

    async def pa_edit_file(
        path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> ToolChunk:
        """Replace exact text in a workspace file, such as one entry of USER.md or MEMORY.md.
        Read the file with pa_read_file first. old_string must match exactly and be unique unless replace_all is true.
        """
        state = await run_db(owned_task, ident, uid)
        target = draft_path(path) if proactive else workspace_path(path)
        if target not in known:
            raise ValueError("Read the file with pa_read_file before editing it")
        if not old_string:
            raise ValueError("old_string must not be empty")
        if old_string == new_string:
            raise ValueError("old_string and new_string are identical")
        provider = get_personal_sandbox_provider()
        memory_file = hosted(target)
        if memory_file:
            current = await run_db(_pa_files.read_file, state["agent_id"], target)
            content = (current["content"] or "").encode()
        else:
            content = await provider.get_file(state["box"], target, user_id=uid)
        if len(content) > 2 * 1024 * 1024:
            raise ValueError("Use Bash to edit a large file")
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Only UTF-8 text files can be edited") from None
        count = text.count(old_string)
        if count == 0:
            raise ValueError("old_string was not found; read the file again")
        if count > 1 and not replace_all:
            raise ValueError(
                "old_string occurs " + str(count) + " times; add context or set replace_all"
            )
        updated = (
            text.replace(old_string, new_string)
            if replace_all
            else text.replace(old_string, new_string, 1)
        )
        if len(updated.encode()) > 2 * 1024 * 1024:
            raise ValueError("File too large")
        if memory_file and store.is_memory(_pa_files.relative(target)):
            await asyncio.to_thread(remember, target, updated, current["etag"])
        elif memory_file:
            data = await run_db(
                _pa_files.write_file, state["agent_id"], target, updated, current["etag"]
            )
            versions[target] = data["etag"]
        else:
            await run_db(platform_only, target)
            await provider.put_file(state["box"], target, updated, user_id=uid)
        return response({"path": path, "replacements": count if replace_all else 1})

    return pa_read_file, pa_write_file, pa_edit_file

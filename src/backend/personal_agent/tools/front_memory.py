"""The memory tools of the agent's own turn: read, search and change the memory wiki and the persona files."""

from agentscope.tool._response import ToolChunk
from core.foundation.db.engine import SessionLocal
from core.foundation.db.threads import off_loop
from personal_agent.constants import JOURNAL_DIR, MEMORY_DIR, WORKSPACE, WRITER_ONLINE
from personal_agent.context import AgentContext
from personal_agent.memory import store
from personal_agent.models import PersonalAgent
from personal_agent.tools.responses import response
from personal_agent.workspace.files import read_file, relative, write_file


def build_memory_tools(access):
    """(pa_memory_read, pa_memory_search, pa_memory_edit, pa_memory_write), guarded by a TurnAccess."""
    turn, checked, attended, workspace, uid = (
        access.turn,
        access.checked,
        access.attended,
        access.workspace,
        access.user_id,
    )
    # The etag of each file as this turn last saw it: a write replaces only what was read.
    versions = {}

    def saved(data):
        # A hand-written name line in IDENTITY.md renames the agent everywhere, as in the editor.
        if data["path"] == WORKSPACE + "/IDENTITY.md":
            with SessionLocal() as db:
                AgentContext(db, uid).identity.adopt_identity_name(data.get("content") or "")
        return response({"path": data["path"], "saved": True})

    def remember(change):
        """Save a memory file through the store as this turn (writer ONLINE, the turn's source id)."""
        state = turn()
        with checked(state) as db:
            data = change(db, db.get(PersonalAgent, state.agent_id), state.source_id)
            version = data.pop("version")
            db.commit()
        versions[data["path"]] = data["etag"]
        return response({"path": data["path"], "saved": True, "changed": version is not None})

    @off_loop
    def pa_memory_read(path: str, offset: int = 0, limit: int = 60) -> ToolChunk:
        """Read a memory page or a workspace file. A page under memory/ or journal/ is read by lines:
        offset is the first line (0-based), limit the number of lines (default the first 60; a large
        page starts with its ## Current picture). USER.md, MEMORY.md and the persona files
        (AGENTS.md, SOUL.md, IDENTITY.md, HEARTBEAT.md, BOOTSTRAP.md) are returned whole."""
        data = read_file(workspace(), path)
        versions[data["path"]] = data["etag"]
        text = data["content"] or ""
        rel = data["path"][len(WORKSPACE) + 1 :]
        if rel.split("/")[0] not in (MEMORY_DIR, JOURNAL_DIR):
            return response(
                {
                    "path": data["path"],
                    "content": text[:50000],
                    "truncated": data["truncated"] or len(text) > 50000,
                }
            )
        from personal_agent.memory import usage

        usage.touch(workspace(), [rel])
        lines = text.splitlines()
        start, count = max(0, offset), max(1, min(limit, 400))
        part = "\n".join(lines[start : start + count])[:50000]
        return response(
            {
                "path": data["path"],
                "content": part,
                "offset": start,
                "lines": len(lines),
                "more": start + count < len(lines),
                "truncated": data["truncated"],
            }
        )

    @off_loop
    def pa_memory_search(query: str) -> ToolChunk:
        """Search the memory wiki and the daily records (journal/) for words. Returns the pages whose
        name, description or aliases match, the matching lines of pages (path and line number) and
        matching journal lines, newest day first. Search before you create a page."""
        from personal_agent.memory.search import search

        return response(search(workspace(), query[:200], used=True))

    @off_loop
    def pa_memory_edit(path: str, old_string: str, new_string: str) -> ToolChunk:
        """Replace one exact, unique passage of a memory page (memory/<type>-<name>.md), USER.md,
        MEMORY.md or a persona file. Read the file first. A fact line you add or change ends with
        [src: <本轮来源 id> | as-of: <YYYY-MM-DD>]; correct an outdated fact as "was X until <date>"."""
        attended()
        if store.is_memory(relative(path)):
            return remember(
                lambda db, agent, sid: store.edit(
                    db, agent, path, old_string, new_string, writer=WRITER_ONLINE, source_id=sid
                )
            )
        agent = workspace()
        current = read_file(agent, path)
        text = current["content"] or ""
        if not old_string or text.count(old_string) != 1:
            raise ValueError("old_string must occur exactly once; read the file again")
        data = write_file(agent, path, text.replace(old_string, new_string, 1), current["etag"])
        versions[data["path"]] = data["etag"]
        return saved(data)

    @off_loop
    def pa_memory_write(path: str, content: str) -> ToolChunk:
        """Create a memory page, or replace one you have read: memory/<type>-<name>.md with the
        frontmatter and fact lines that memory/_schema.md describes. Also creates or replaces USER.md,
        MEMORY.md or a persona file. Search first and update the page that exists instead of making
        another. memory/_index.md, memory/_schema.md and journal/ are written by the platform."""
        attended()
        target = WORKSPACE + "/" + relative(path)
        if store.is_memory(relative(path)):
            return remember(
                lambda db, agent, sid: store.write(
                    db,
                    agent,
                    path,
                    content,
                    versions.get(target, ""),
                    writer=WRITER_ONLINE,
                    source_id=sid,
                )
            )
        data = write_file(workspace(), path, content, versions.get(target, ""))
        versions[target] = data["etag"]
        return saved(data)

    return pa_memory_read, pa_memory_search, pa_memory_edit, pa_memory_write

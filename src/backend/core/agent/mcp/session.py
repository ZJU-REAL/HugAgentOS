"""One live SDK session: its owner task, discovered surface and call admission."""

import asyncio
import contextvars
from contextlib import AsyncExitStack, asynccontextmanager

from core.agent.mcp.breaker import record_success
from core.agent.mcp.callbacks import route
from core.agent.mcp.client import ToolSchemaChanged, discovery_timeout, make_client
from core.foundation.infra.concurrency.background import cancel_and_join
from core.foundation.infra.hashing import stable_json_hash
from mcp import types

# Server notices that what it lists has changed since this session listed it.
_LIST_CHANGED = (
    types.ToolListChangedNotification,
    types.ResourceListChangedNotification,
    types.PromptListChangedNotification,
)

MAX_PAGES = 100


class CallGate:
    """Read-only calls share the session; writes run alone."""

    def __init__(self):
        self._readers = 0
        self._writer = False
        self._changed = asyncio.Condition()

    @asynccontextmanager
    async def _hold(self, exclusive):
        async with self._changed:
            if exclusive:
                await self._changed.wait_for(lambda: not self._writer and not self._readers)
                self._writer = True
            else:
                await self._changed.wait_for(lambda: not self._writer)
                self._readers += 1
        try:
            yield
        finally:
            async with self._changed:
                if exclusive:
                    self._writer = False
                else:
                    self._readers -= 1
                self._changed.notify_all()

    def shared(self):
        return self._hold(False)

    def exclusive(self):
        return self._hold(True)


async def _pages(method, field):
    items, cursor, seen = [], None, set()
    for _ in range(MAX_PAGES):
        page = await method(cursor=cursor)
        items.extend(getattr(page, field))
        cursor = page.next_cursor
        if cursor is None:
            return items
        if cursor in seen:
            raise ValueError("MCP pagination cursor repeated")
        seen.add(cursor)
    raise ValueError(f"MCP {field} listing exceeded {MAX_PAGES} pages")


def tool_signature(descriptors):
    """Digest of the exact tool surface a run's permissions were decided on."""
    return stable_json_hash(sorted((d.name, d.model_dump(mode="json")) for d in descriptors))


class Session:
    """Owns one SDK client from a dedicated task, so any run's task may call through it.

    A deferred session starts from a listing of the same server and connects on its first
    call; until then it holds no connection, and the run sees the listed surface. Once
    connected it is an ordinary session that later runs of the chat may reuse.
    """

    def __init__(self, name, cfg):
        self.name, self.cfg = name, cfg
        self.client = None
        self.ready = False
        self.descriptors = []
        self.context = []  # (kind, descriptor) for advertised resources, templates and prompts
        # The server's own usage guidance from the initialize handshake (empty when it sends none).
        self.instructions = ""
        self.signature = None  # tool_signature(descriptors) once listed
        self.calls = CallGate()
        self.in_flight = set()
        self.failed = False
        # The server announced a changed listing: this session must not start new runs,
        # and whoever cached its listing is told (on_lists_changed).
        self.lists_changed = False
        self.on_lists_changed = None
        # Deferred sessions only: the tool surface the run was built on, whether the live
        # one differs, the first connection failure (later calls in the run fail fast)
        # and the observers of a failed and a successful connection.
        self.expected_tools = None
        self.surface_changed = False
        self.connect_error = None
        self.on_connect_failure = None
        self.on_connected = None
        self._connecting = asyncio.Lock()
        self._closed = False
        self._stop = asyncio.Event()
        self._owner = None

    @property
    def stopped(self):
        return (
            self._closed
            or self._stop.is_set()
            or self.failed
            or (self._owner is not None and self._owner.done())
        )

    async def _sampling(self, context, params):
        call = route(self)
        if call is None:
            return types.ErrorData(code=-32600, message="No active sampling scope")
        return await call.dispatch("sampling", context, params)

    async def _elicitation(self, context, params):
        call = route(self)
        if call is None:
            return types.ElicitResult(action="decline")
        return await call.dispatch("elicitation", context, params)

    async def _message(self, message):
        if isinstance(message, _LIST_CHANGED):
            self._lists_changed()

    def _lists_changed(self):
        if not self.lists_changed:
            self.lists_changed = True
            if self.on_lists_changed is not None:
                self.on_lists_changed()

    async def still_lists(self, signature):
        """Whether this open session may start another run built on ``signature``.

        One tools/list on the open connection, no handshake: it proves the session still
        answers (a stateful server may have restarted or expired it) and that the tools,
        whose annotations decide approval, are the ones the run is built on, as a run
        that connected afresh would have checked."""
        if self.stopped or self.lists_changed or not self.ready or self.signature != signature:
            return False
        try:
            async with asyncio.timeout(discovery_timeout(self.cfg)):
                descriptors = (
                    await _pages(self.client.list_tools, "tools")
                    if self.client.server_capabilities.tools is not None
                    else []
                )
        except ToolSchemaChanged:
            descriptors = None
        except Exception:  # noqa: BLE001 - any failure means the session cannot be reused
            return False
        if descriptors is None or tool_signature(descriptors) != signature:
            self._lists_changed()  # changed without saying so: the cached listing goes too
            return False
        return True

    async def _discover(self, client):
        capabilities = client.server_capabilities
        # Optional guidance: a client without it must not fail discovery.
        self.instructions = str(getattr(client, "instructions", None) or "").strip()
        descriptors = []
        if capabilities.tools is not None:
            descriptors = await _pages(client.list_tools, "tools")
            names = [d.name for d in descriptors]
            if len(names) != len(set(names)):
                raise ValueError("Duplicate MCP tool name")
            client.freeze(descriptors)
        self.descriptors = descriptors
        self.signature = tool_signature(descriptors)
        if self.expected_tools is not None:
            # A deferred run's tools were built on a listing. A changed live list does not
            # fail the server: each tool checks its own definition before calling
            # (RemoteTool). While the tools stand, so do the listed resources and prompts.
            self.surface_changed = self.signature != self.expected_tools
            if not self.surface_changed:
                return
        listings = []
        if capabilities.resources is not None:
            listings += [
                ("resource", client.list_resources, "resources"),
                ("resource_template", client.list_resource_templates, "resource_templates"),
            ]
        if capabilities.prompts is not None:
            listings.append(("prompt", client.list_prompts, "prompts"))
        found = await asyncio.gather(*(_pages(method, field) for _, method, field in listings))
        self.context = [
            (kind, item) for (kind, _, _), items in zip(listings, found) for item in items
        ]

    async def _own(self, client, ready):
        try:
            async with AsyncExitStack() as stack:
                await stack.enter_async_context(client)
                self.client = client
                await self._discover(client)
                ready.set_result(None)
                await self._stop.wait()
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(exc)
            else:
                raise

    async def _start(self):
        client = make_client(
            self.name,
            self.cfg,
            sampling_callback=self._sampling,
            elicitation_callback=self._elicitation,
            message_handler=self._message,
        )
        ready = asyncio.get_running_loop().create_future()
        # A fresh context keeps run-scoped ContextVars out of the long-lived session task.
        self._owner = asyncio.create_task(
            self._own(client, ready), name=f"mcp-session:{self.name}", context=contextvars.Context()
        )
        try:
            await asyncio.wait_for(asyncio.shield(ready), timeout=discovery_timeout(self.cfg))
        except BaseException:
            self._stop.set()
            try:
                await cancel_and_join(self._owner)
            finally:
                if ready.done() and not ready.cancelled():
                    ready.exception()
            raise
        self.ready = True
        # Any working connection, whatever opened it, ends the server's failure cooldown.
        record_success(self.name)

    @classmethod
    async def open(cls, name, cfg):
        session = cls(name, cfg)
        await session._start()
        return session

    @classmethod
    def deferred(cls, name, cfg, *, descriptors, context, instructions, signature):
        """A session bound to a listing whose ``tool_signature`` is ``signature``."""
        session = cls(name, cfg)
        session.descriptors, session.context, session.instructions = (
            descriptors,
            context,
            instructions,
        )
        session.expected_tools = session.signature = signature
        return session

    async def connect(self):
        """Connect a deferred session once; concurrent first calls share the attempt."""
        if self.ready:
            return
        async with self._connecting:
            if self.ready:
                return
            if self.connect_error is not None:
                raise self.connect_error
            if self._closed:
                raise RuntimeError("MCP run lease is closed")
            try:
                await self._start()
            except BaseException as exc:
                if not self._closed:
                    # Leave the session unconnected rather than stopped: a cancelled
                    # attempt may be retried, a failed one answers from connect_error.
                    self._owner, self.client, self._stop = None, None, asyncio.Event()
                if isinstance(exc, Exception):
                    self.connect_error = exc
                    if self.on_connect_failure is not None:
                        self.on_connect_failure(exc)
                raise
            # Called once, then dropped: it holds the run's agent, and a pooled session outlives the run.
            on_connected, self.on_connected = self.on_connected, None
            if on_connected is not None and not self._closed:
                on_connected(self)

    async def close(self):
        self._closed = True
        self._stop.set()
        if self._owner is not None:
            try:
                await asyncio.shield(self._owner)
            except Exception:  # noqa: BLE001 - the connection had already failed: it is closed
                pass

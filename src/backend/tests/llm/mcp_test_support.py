"""Real MCP servers over HTTP and STDIO, and the run bindings that call them."""

import asyncio
import socket
import sys
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

import uvicorn
from agentscope.message import TextBlock
from agentscope.model import ChatResponse
from core.agent.mcp.callbacks import Interactions
from core.agent.mcp.lifetime import discover
from mcp.client.session import ClientSession
from mcp.server.mcpserver import MCPServer
from tests.llm.conftest import CaptureModel


@asynccontextmanager
async def serve_app(app):
    """``app`` on a free local port, ready to accept requests."""
    # asyncio enables TCP_NODELAY only on a socket that names its protocol; without it each
    # request waits out a delayed ACK (~40 ms on Linux).
    sock = socket.socket(proto=socket.IPPROTO_TCP)
    sock.bind(("127.0.0.1", 0))
    http = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    task = asyncio.create_task(http.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(10):
            while not http.started:
                if task.done():
                    await task
                await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        http.should_exit = True
        await asyncio.wait_for(task, timeout=10)
        sock.close()


@asynccontextmanager
async def probe_server(mcp_server=None, *, json_response=True):
    intervals = {}
    server = mcp_server or MCPServer("parallel-probe")

    async def probe(item: int) -> str:
        started = time.monotonic()
        await asyncio.sleep(0.4)
        intervals[item] = (started, time.monotonic())
        return f"completed-{item}"

    if mcp_server is None:
        server.tool(annotations={"readOnlyHint": True})(probe)
    app = server.streamable_http_app(stateless_http=True, json_response=json_response)
    async with serve_app(app) as base:
        yield base + "/mcp", intervals


def http_cfg(url, **extra):
    return {"transport": "streamable_http", "url": url, **extra}


def stdio_cfg(tmp_path, body: str, name: str = "server"):
    script = tmp_path / f"{name}.py"
    script.write_text(body)
    return {"transport": "stdio", "command": sys.executable, "args": [str(script)]}


def stdio_server(tmp_path, tools: str, name: str = "server"):
    """A STDIO server module: ``tools`` registers on ``s``."""
    head = f"from mcp.server.mcpserver import Context, MCPServer\ns = MCPServer('{name}')\n"
    return stdio_cfg(tmp_path, head + tools + "\ns.run()\n", name)


@asynccontextmanager
async def connected(name, cfg, **kwargs):
    resource = await discover(name, cfg, **kwargs)
    try:
        yield resource
    finally:
        await resource.close()


def by_name(resource):
    return {tool.name: tool for tool in resource.tools}


def by_kind(resource):
    return {tool.kind: tool for tool in resource.tools if hasattr(tool, "kind")}


def state_of(chunk):
    return str(getattr(chunk.state, "value", chunk.state))


def texts(chunk):
    return [block.text for block in chunk.content if isinstance(block, TextBlock)]


def leftover_owners(name):
    """Session owner tasks of ``name`` still running."""
    tasks = asyncio.all_tasks()
    return [t for t in tasks if t.get_name() == f"mcp-session:{name}" and not t.done()]


def run_binding(answer="Paris", chat="mcp-chat", user="mcp-user"):
    """The interactions of one run whose model answers sampling requests with ``answer``."""

    class Model(CaptureModel):
        async def __call__(self, messages, tools=None, **kwargs):
            assert tools is None and kwargs["max_tokens"] == 10
            assert "private-history" not in str(messages)
            return ChatResponse(content=[TextBlock(text=answer)], is_last=True)

    request = SimpleNamespace(chat_id=chat, run_id="", current_user_id=user)
    state = SimpleNamespace(pending_mcp_progress=[])
    return Interactions(request, "probe", True, agent=SimpleNamespace(model=Model(), state=state))


def library():
    server = MCPServer("library", instructions="Use lookup for catalogue questions.")

    @server.tool(annotations={"readOnlyHint": True})
    def lookup(title: str) -> str:
        """Find a book."""
        return "found " + title

    @server.tool()
    def borrow(title: str) -> str:
        return "borrowed " + title

    @server.resource("library://hours")
    def hours() -> str:
        return "9-17"

    @server.prompt()
    def recommend(topic: str) -> str:
        return "Recommend a book about " + topic

    return server


@asynccontextmanager
async def sent_requests():
    """The MCP requests the block sends through the SDK, by method."""
    sent, original = [], ClientSession.send_request

    async def counting(self, request, *args, **kwargs):
        sent.append(getattr(request, "method", type(request).__name__))
        return await original(self, request, *args, **kwargs)

    with patch.object(ClientSession, "send_request", counting):
        yield sent

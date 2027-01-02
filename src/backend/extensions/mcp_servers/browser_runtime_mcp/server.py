"""Plugin browser tools forward trusted invocation context to the owning backend."""
import uuid
import base64
from core.foundation.infra.network.outbound_http import response_error
from mcp.server.mcpserver.utilities.types import Image
from typing import Any
import httpx
from mcp.server.mcpserver import Context, MCPServer
# The SDK hides the message of any other exception from the model, and the browser skill acts on these codes.
from mcp.server.mcpserver.exceptions import ToolError
from extensions.mcp_servers._backend import backend_url, internal_token, tls_context
from extensions.mcp_servers.constants import HDR_CHAT, HDR_CONV, HDR_USER
from extensions.mcp_servers._ports import PORTS
from extensions.mcp_servers._serve import run

mcp = MCPServer("browser-automation")

async def call(ctx, action, resource_id=None, params=None, checkpoint_id=None):
    headers = ctx.request_context.request.headers
    from core.capabilities.mcp.invocation import verify
    claims = verify(headers, "browser_runtime")
    plugin_id = claims.get("plugin", "")
    slug = plugin_id.split(":", 2)[2] if plugin_id else "browser-automation"
    user_id = headers.get(HDR_USER, "")
    chat_id = headers.get(HDR_CHAT) or headers.get(HDR_CONV, "")
    if not user_id or not chat_id:
        raise ToolError("conversation_identity_required")
    async with httpx.AsyncClient(timeout=120, trust_env=False, verify=tls_context()) as client:
        response = await client.post(backend_url() + "/v1/internal/plugin-resources/tool", json={
            "slug": slug, "install_id": plugin_id or None, "module_id": "browser", "chat_id": chat_id,
            "resource_id": resource_id, "action": action, "params": params or {},
            "checkpoint_id": checkpoint_id, "command_id": uuid.uuid4().hex,
        }, headers={"X-Internal-Token": internal_token(), "X-Current-User-Id": user_id,
                    "X-Chat-Id": chat_id, "X-Hugagent-Mcp-Audience": "browser_runtime",
                    "X-Hugagent-Invocation": headers.get("X-Hugagent-Invocation", ""),
                    "X-Hugagent-Plugin-Id": plugin_id})
        if response.status_code >= 400:
            raise ToolError(response_error(response, f"browser_runtime_http_{response.status_code}"))
        return response.json()["data"]

@mcp.tool()
async def browser_open(ctx: Context, resource_id: str | None = None, checkpoint_id: str | None = None) -> dict:
    """Create a browser in this conversation, or resume an exact session. Opens its live Canvas. Reuse the returned resource_id in every later call. Optional checkpoint_id restores a login explicitly saved by the user."""
    return await call(ctx, "open", resource_id, checkpoint_id=checkpoint_id)

@mcp.tool()
async def browser_observe(ctx: Context, resource_id: str, action: str = "snapshot", selector: str = "body"):
    """Observe the shared browser: snapshot, text, screenshot or state. Observation pauses during manual/private control. Snapshot before selecting a locator."""
    if action not in {"snapshot", "text", "screenshot", "state"}:
        raise ToolError("unsupported_observation")
    result = await call(ctx, action, resource_id, {"selector": selector})
    if action == "screenshot":
        return Image(data=base64.b64decode(result["data"], validate=True), format="png")
    return result

@mcp.tool()
async def browser_action(ctx: Context, resource_id: str, action: str, params: dict[str, Any] | None = None) -> dict:
    """Operate the shared browser. Actions: navigate(url), click(selector or role/name), fill(text,selector or role/name), select(value,selector), key(key), back, forward, reload, new_tab(url), select_tab(tab_id), close_tab(tab_id), dialog(accept,text), upload(files), resize(width,height), retain_download(download_id) to persist a download as a conversation artifact before closing. Use observed locators; stop when control is held by the user. Never repeat a submitted action after a connection error without inspecting the page."""
    if action not in {"navigate", "click", "fill", "select", "key", "back", "forward", "reload", "new_tab", "select_tab", "close_tab", "dialog", "upload", "resize", "retain_download"}:
        raise ToolError("unsupported_action")
    return await call(ctx, action, resource_id, params)

@mcp.tool()
async def browser_close(ctx: Context, resource_id: str) -> dict:
    """Explicitly close the browser process and invalidate its viewing tickets."""
    return await call(ctx, "close", resource_id)

if __name__ == "__main__":
    run(mcp, PORTS["browser_runtime"])

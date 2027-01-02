"""Shadow re-run through the real main-agent turn: fake model, real MCP tools.

The scripted model reads the overridden skill, then calls a tool that reads and one that
writes. Both really run when the task is done again; restricted to read-only tools the
write does not. Nothing of the run may be persisted.
"""
import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("read_only", [False, True])
def test_shadow_run_uses_the_draft_and_persists_nothing(tmp_path, read_only):
    script = r'''
import asyncio, json, os, socket
READ_ONLY = os.environ["TEST_READ_ONLY"] == "1"
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from mcp.server.mcpserver import MCPServer
from tests.llm.test_mcp_parallel_execution import probe_server
from core.foundation.db.engine import Base, engine, SessionLocal
from core.foundation.db.models import (AdminMcpServer, AdminSkill, ChatMessage, ChatRun, ChatSession,
                            SkillCallLog, ToolCallLog, UserShadow)
from core.models.repository import create_provider, assign_role
from core.foundation.harness.registry import load_models
from features.installed import INSTALLED_FEATURES
from features import register_product_tools, register_run_capabilities, register_model_credentials
register_product_tools()
register_run_capabilities()
register_model_credentials()
load_models(INSTALLED_FEATURES)
Base.metadata.create_all(engine)
from core.agent.turn import shadow

SCRIPT = [
    ("view_text_file", {"file_path": "/workspace/skills/demo/SKILL.md"}),
    ("lookup", {"q": "fresh"}),
    ("submit", {"x": 1}),
]

async def run():
    calls = {"lookup": [], "submit": []}
    mcp = MCPServer("shadow-probe")

    @mcp.tool(annotations={"readOnlyHint": True})
    async def lookup(q: str) -> str:
        calls["lookup"].append(q)
        return f"live-{q}"

    @mcp.tool(annotations={"readOnlyHint": False})
    async def submit(x: int) -> str:
        calls["submit"].append(x)
        return "submitted"

    requests = []
    model_app = FastAPI()

    @model_app.post("/v1/chat/completions")
    async def complete(request: Request):
        body = await request.json()
        requests.append(body)
        step = len(requests) - 1
        if step < len(SCRIPT):
            name, args = SCRIPT[step]
            delta = {"role": "assistant", "tool_calls": [{"index": 0, "id": f"call-{step}", "type": "function",
                                                          "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}
            finish = "tool_calls"
        else:
            delta = {"role": "assistant", "content": "shadow answer"}
            finish = "stop"
        async def stream():
            yield "data: " + json.dumps({"id": "f", "object": "chat.completion.chunk", "created": 1, "model": "fixture",
                                         "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}) + "\n\n"
            yield "data: " + json.dumps({"id": "f", "object": "chat.completion.chunk", "created": 1, "model": "fixture",
                                         "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream")

    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(model_app, log_level="error"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(10):
            while not server.started:
                await asyncio.sleep(.01)
        async with probe_server(mcp) as (url, _):
            with SessionLocal() as db:
                model = create_provider(db, display_name="fixture", provider_type="chat",
                                        base_url=f"http://127.0.0.1:{port}/v1", api_key="test-only", model_name="fixture",
                                        extra_config={"context_length": 32768, "api_protocol": "chat_completions"})
                assign_role(db, "main_agent", model.provider_id)
                db.add(UserShadow(user_id="owner", username="Owner"))
                db.add(AdminMcpServer(server_id="probe-server", display_name="Probe", owner_user_id="owner",
                                      is_enabled=True, transport="streamable_http", url=url))
                db.add(AdminSkill(skill_id="demo", display_name="demo", description="fixture",
                                  skill_content="---\nname: demo\ndescription: fixture\n---\nLIVE-BODY\n"))
                db.commit()
            result = await shadow.run_shadow(
                user_id="owner",
                question="请按技能处理",
                skill_ids=["demo"],
                skill_overrides={"demo": shadow.SkillDraft(
                    skill_content="---\nname: demo\ndescription: fixture\n---\nDRAFT-BODY\n")},
                prompt_overrides={"system": {"parts": [
                    {"part_id": "core", "content": "SHADOW-PROMPT-MARKER", "is_enabled": True}]}},
                read_only_tools=() if READ_ONLY else None,
                timeout_s=120,
                base_context={"model_name": None, "enabled_mcps": ["probe-server"],
                              "enabled_skills": ["demo"], "enabled_agents": [], "enabled_kbs": [],
                              "chat_mode": "medium", "enable_thinking": False},
            )
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)
        sock.close()

    print("RESULT", json.dumps({"status": result.status, "reason": result.reason, "answer": result.answer,
                                "tool_calls": result.tool_calls}, ensure_ascii=False))
    messages = json.dumps(requests, ensure_ascii=False)
    assert "SHADOW-PROMPT-MARKER" in json.dumps(requests[0]["messages"][0], ensure_ascii=False)
    assert "DRAFT-BODY" in messages and "LIVE-BODY" not in messages
    assert "live-fresh" in messages
    assert (shadow.SKIPPED_TEXT in messages) is READ_ONLY
    assert calls == {"lookup": ["fresh"], "submit": [] if READ_ONLY else [1]}, calls
    sources = [(c["tool_name"], c["source"]) for c in result.tool_calls]
    assert sources == [("view_text_file", "live"), ("lookup", "live"),
                       ("submit", "blocked" if READ_ONLY else "live")], sources
    assert result.status == "completed", result
    assert result.answer == "shadow answer"
    await asyncio.sleep(0.5)  # let any (wrongly) scheduled log writes land
    with SessionLocal() as db:
        for model_cls in (ChatSession, ChatRun, ChatMessage, ToolCallLog, SkillCallLog):
            assert db.query(model_cls).count() == 0, model_cls.__name__
        live = db.get(AdminSkill, "demo")
        assert "LIVE-BODY" in live.skill_content

asyncio.run(run())
engine.dispose()
'''
    env = dict(
        os.environ,
        DATABASE_URL=f"sqlite:///{tmp_path / 'shadow.db'}",
        REDIS_URL="",
        TEST_READ_ONLY="1" if read_only else "0",
        JX_CAPABILITIES_ENABLED="false",
        LOCAL_MODE="false",
        SANDBOX_TOOLS_ENABLED="false",
    )
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=180
    )
    assert result.returncode == 0, result.stdout[-8000:] + result.stderr[-8000:]

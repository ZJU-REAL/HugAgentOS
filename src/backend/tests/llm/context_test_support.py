"""Builders shared by the context, compaction and history-replay tests."""

import dataclasses
from types import SimpleNamespace

import pytest
from agentscope.agent import ContextConfig
from agentscope.skill import Skill, SkillLoaderBase
from core.agent.context.items import ContextItem, make_text_context_item
from core.agent.context.messages.live_input import next_request_sequence, render_context_item
from core.agent.loop.compacting_agent import CompactingAgent
from core.agent.loop.state import AgentRuntimeState
from core.foundation.config import settings as config_settings
from core.foundation.harness.constants import (
    KIND_TOOL_CALL,
    KIND_TOOL_RESULT,
    KIND_USER_INPUT,
    POLICY_NEVER,
)


class CountingSkillLoader(SkillLoaderBase):
    calls = 0

    async def list_skills(self):
        self.calls += 1
        return [Skill("skill-a", "Skill A", "/skills/a", "instructions", 0.0)]


def request_message(context, text="现在的问题"):
    """The live user instruction, sequenced after ``context`` the way a turn adds it."""
    seq = next_request_sequence(context)
    return render_context_item(
        make_text_context_item(
            text,
            item_id=f"request:{seq}",
            kind=KIND_USER_INPUT,
            origin="user:chat",
            trust="user",
            created_seq=seq,
            priority=1_000,
            token_budget=100_000,
            truncation_policy=POLICY_NEVER,
        )
    )


def context_item(item_id, content, **overrides):
    """One context item: a user text unless ``overrides`` say otherwise."""
    fields = {
        "kind": KIND_USER_INPUT,
        "origin": "user:chat",
        "trust": "user",
        "visibility": "model",
        "priority": 500,
        "token_budget": 100,
        "truncation_policy": "head_tail",
        "cache_class": "dynamic",
        "created_seq": 1,
        "render_role": "user",
        **overrides,
    }
    fields.setdefault("message_group", f"message:{fields['created_seq']}")
    return ContextItem.create(item_id=item_id, content=content, **fields)


def tool_call_item(item_id, call_id, *, created_seq=2, **overrides):
    content = {"type": "tool_call", "id": call_id, "name": "read", "input": "{}"}
    fields = {"kind": KIND_TOOL_CALL, "origin": "agent:tool_call", "trust": "assistant"}
    fields.update(priority=700, truncation_policy=POLICY_NEVER, render_role="assistant")
    fields.update(pair_id=call_id, created_seq=created_seq, **overrides)
    return context_item(item_id, content, **fields)


def tool_result_item(item_id, call_id, output, *, created_seq=3, **overrides):
    content = {"type": "tool_result", "id": call_id, "name": "read", "output": output}
    fields = {"kind": KIND_TOOL_RESULT, "origin": "tool:read", "trust": "tool", "priority": 700}
    fields.update(token_budget=200, render_role="assistant", pair_id=call_id)
    return context_item(item_id, content, **{**fields, "created_seq": created_seq, **overrides})


def set_compaction(monkeypatch, **overrides):
    real = config_settings.settings
    compaction = dataclasses.replace(real.compaction, **overrides)
    monkeypatch.setattr(
        config_settings, "settings", dataclasses.replace(real, compaction=compaction)
    )


def bare_compacting_agent(
    context, *, window=1000, chat_id="chat-1", offloader=None, sys_prompt="", tool_schemas=None
):
    """Only what the compaction hook reads: ``__init__`` needs a live model and toolkit."""
    agent = object.__new__(CompactingAgent)
    agent._jx_observation = None
    agent._jx_compacted_cursor = None
    agent._jx_trigger_ratio = 0.8
    agent.model = SimpleNamespace(context_size=window, model="demo")
    agent.offloader = offloader
    agent.context_config = ContextConfig()
    agent.state = AgentRuntimeState(
        context=list(context), summary="", chat_id=chat_id, session_id="sess-1"
    )
    agent._jx_compaction_system_prompt = sys_prompt
    agent._jx_compaction_tool_schemas = tool_schemas
    return agent


@pytest.fixture
def media_db(tmp_path, monkeypatch):
    """Tool media stored in a temporary SQLite database, with an empty read cache."""
    from core.agent.context import tool_media_store
    from core.foundation.db.models import ToolMediaBlob
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{tmp_path}/media.db")
    ToolMediaBlob.__table__.create(engine, checkfirst=True)
    monkeypatch.setattr(tool_media_store, "SessionLocal", sessionmaker(bind=engine))
    tool_media_store.reset_cache()
    yield engine
    tool_media_store.reset_cache()

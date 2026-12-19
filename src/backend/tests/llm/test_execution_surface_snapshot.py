"""The manifest and AgentScope request must consume one frozen surface."""
from __future__ import annotations

import pytest
from agentscope.message import UserMsg
from agentscope.skill import Skill, SkillLoaderBase
from core.harness.execution_manifest import PromptManifestBuilder, stable_hash
from core.llm.constants import KIND_USER_INPUT, POLICY_NEVER
from core.llm.context.adapter import AgentScopeContextAdapter
from core.llm.context.compaction import build_compacted_history
from core.llm.context.items import make_text_context_item
from core.llm.context.rendering import next_request_sequence, render_context_item
from core.llm.runtime.manifest_agent import ManifestBoundAgent
from core.llm.runtime.message_compat import session_to_msgs
from core.llm.tools.ontology_toolkit import OntologyFilteredToolkit
from tests.llm.conftest import CaptureModel


class CountingSkillLoader(SkillLoaderBase):
    def __init__(self, *, moving: bool = False) -> None:
        self.calls = 0
        self.moving = moving

    async def list_skills(self):
        self.calls += 1
        suffix = str(self.calls) if self.moving else "stable"
        return [Skill(f"skill-{suffix}", f"Skill surface {suffix}", f"/skills/{suffix}", f"instructions-{suffix}", float(self.calls))]


def _make_agent(name: str, *, model=None, toolkit=None, system_prompt: str = "rules", **kwargs):
    model = model or CaptureModel()
    agent = ManifestBoundAgent(
        name=name,
        system_prompt=system_prompt,
        model=model,
        toolkit=toolkit or OntologyFilteredToolkit(),
        **kwargs,
    )
    return agent, model


def _user_request_msg(agent: ManifestBoundAgent, text: str):
    seq = next_request_sequence(agent.state.context)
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


@pytest.mark.asyncio
async def test_frozen_surface_is_enumerated_once_and_replayed_via_public_reply():
    loader = CountingSkillLoader()
    toolkit = OntologyFilteredToolkit(skills_or_loaders=[loader])
    snapshot = await toolkit.freeze_execution_surface()
    agent, model = _make_agent("snapshot-test", toolkit=toolkit, system_prompt="base-system-prompt")

    reply = await agent.reply(UserMsg(name="user", content="hello"))
    model_input = model.calls[0]

    assert loader.calls == 1
    assert reply.get_text_content() == "done"
    assert model_input["tools"] == snapshot.tool_schemas
    assert model_input["messages"][0].get_text_content() == "base-system-prompt\n" + snapshot.skill_instructions
    assert model_input["tools"][0]["function"]["name"] == toolkit.builtin_skill_viewer.tool.name


@pytest.mark.asyncio
async def test_public_reply_uses_injected_context_adapter_factory():
    created = []

    class RecordingAdapter(AgentScopeContextAdapter):
        def items_from_messages(self, *args, **kwargs):
            created.append("items")
            return super().items_from_messages(*args, **kwargs)

    agent, _ = _make_agent("adapter-injection-test", context_adapter_factory=RecordingAdapter)
    await agent.reply(UserMsg(name="user", content="hello"))

    assert agent.context_adapter_factory is RecordingAdapter
    assert created == ["items"]


@pytest.mark.asyncio
async def test_invalidated_surface_creates_explicit_next_generation():
    loader = CountingSkillLoader(moving=True)
    toolkit = OntologyFilteredToolkit(skills_or_loaders=[loader])
    seen = []
    toolkit.set_execution_surface_listener(lambda snapshot: seen.append(snapshot.generation))

    first = await toolkit.freeze_execution_surface()
    toolkit.invalidate_execution_surface()
    second = await toolkit.freeze_execution_surface()

    assert (first.generation, second.generation) == (1, 2)
    assert "skill-1" in first.skill_instructions and "skill-2" in second.skill_instructions
    assert loader.calls == 2
    assert seen == [1, 2]


@pytest.mark.asyncio
async def test_public_reply_assembles_context_and_binds_request_manifest():
    builder = PromptManifestBuilder(context={"workspace_id": "ws-1"})
    builder.add_prompt_section(
        "system/base", "base-system-prompt", origin="prompt:test", trust="platform", priority=1000, cache_class="stable"
    )
    base_manifest = builder.build(final_prompt="base-system-prompt")
    seen = []

    async def bind_request(manifest):
        seen.append(manifest)

    agent, model = _make_agent("context-test", system_prompt="base-system-prompt")
    agent.bind_execution_surface(base_manifest)
    agent.set_context_manifest_listener(bind_request)

    await agent.reply(UserMsg(name="user", content="hello context"))

    request = seen[0]
    context_manifest = request.to_dict()["context_manifest"]
    assert request.context_manifest_hash == stable_hash(context_manifest)
    assert request.aggregate_hash == agent.execution_manifest.aggregate_hash
    assert context_manifest["included"][-1]["kind"] == "user_input"
    assert context_manifest["included"][-1]["origin"] == "user:chat"
    assert context_manifest["budget_details"]["context_window"] == model.context_size
    assert context_manifest["budget_details"]["message_budget"] < model.context_size
    assert model.calls[0]["messages"][-1].get_text_content() == "hello context"
    assert (
        model.calls[0]["messages"][-1].metadata["harness_context_items"][0]["content_hash"]
        == context_manifest["included"][-1]["content_hash"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,history,expected_tail",
    [
        (
            "sequence-test",
            [
                {"role": "user", "content": "question one"},
                {"role": "assistant", "content": "answer one"},
                {"role": "user", "content": "question two"},
                {"role": "assistant", "content": "answer two"},
            ],
            ["question one", "answer one", "question two", "answer two", "current question"],
        ),
        (
            "compaction-sequence-test",
            build_compacted_history(
                "handoff summary",
                [{"role": "user", "content": "retained one"}, {"role": "user", "content": "retained two"}],
            ),
            ["handoff summary", "retained one", "retained two", "current question"],
        ),
    ],
    ids=["multiturn-history", "compaction-summary-retained"],
)
async def test_public_reply_preserves_history_order_before_current_user(name, history, expected_tail):
    agent, model = _make_agent(name)
    agent.state.context.extend(session_to_msgs(history))
    await agent.reply(_user_request_msg(agent, "current question"))
    texts = [message.get_text_content() for message in model.calls[0]["messages"]]
    assert texts[-len(expected_tail) :] == expected_tail


@pytest.mark.asyncio
async def test_public_reply_manifest_accounts_for_every_over_budget_history_candidate():
    agent, _ = _make_agent("complete-candidate-test", model=CaptureModel(context_size=1_400))
    history = [
        {"role": "user", "content": "A" * 4_000},
        {"role": "assistant", "content": "B" * 4_000},
        {"role": "user", "content": "C" * 4_000},
        {"role": "assistant", "content": "D" * 4_000},
    ]
    agent.state.context.extend(session_to_msgs(history))
    await agent.reply(_user_request_msg(agent, "current"))

    manifest = agent.request_context_manifest
    decisions = [*manifest["included"], *manifest["excluded"]]
    history_ids = {entry["item_id"] for entry in decisions if entry["item_id"].startswith("session:")}
    assert history_ids == {"session:0:block:0", "session:1:block:0", "session:2:block:0", "session:3:block:0"}
    assert manifest["excluded"]

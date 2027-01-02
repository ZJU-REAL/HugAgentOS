"""The manifest and AgentScope request must consume one frozen surface."""

import pytest
from agentscope.message import UserMsg
from core.agent.context.compaction import build_compacted_history
from core.agent.context.messages.history import session_to_msgs
from core.agent.loop.manifest_agent import ManifestBoundAgent
from core.agent.loop.toolkit import OntologyFilteredToolkit
from core.foundation.harness.execution_manifest import PromptManifestBuilder, stable_hash
from tests.llm.conftest import CaptureModel
from tests.llm.context_test_support import CountingSkillLoader, request_message


def _make_agent(name: str, *, model=None, toolkit=None, system_prompt: str = "rules"):
    model = model or CaptureModel()
    agent = ManifestBoundAgent(
        name=name,
        system_prompt=system_prompt,
        model=model,
        toolkit=toolkit or OntologyFilteredToolkit(),
    )
    return agent, model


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
    assert (
        model_input["messages"][0].get_text_content()
        == "base-system-prompt\n" + snapshot.skill_instructions
    )
    assert model_input["tools"][0]["function"]["name"] == toolkit.builtin_skill_viewer.tool.name


@pytest.mark.asyncio
async def test_public_reply_assembles_context_and_binds_request_manifest():
    builder = PromptManifestBuilder(context={"workspace_id": "ws-1"})
    builder.add_prompt_section(
        "system/base",
        "base-system-prompt",
        origin="prompt:test",
        trust="platform",
        priority=1000,
        cache_class="stable",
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
            "multiturn",
            [
                {"role": "user", "content": "question one"},
                {"role": "assistant", "content": "answer one"},
                {"role": "user", "content": "question two"},
            ],
            ["question one", "answer one", "question two", "current question"],
        ),
        (
            "compacted",
            build_compacted_history("summary", [{"role": "user", "content": "retained"}]),
            ["summary", "retained", "current question"],
        ),
    ],
)
async def test_public_reply_preserves_history_order_before_current_user(
    name, history, expected_tail
):
    agent, model = _make_agent(name)
    agent.state.context.extend(session_to_msgs(history))
    await agent.reply(request_message(agent.state.context, "current question"))
    texts = [message.get_text_content() for message in model.calls[0]["messages"]]
    assert texts[-len(expected_tail) :] == expected_tail


@pytest.mark.asyncio
async def test_public_reply_manifest_accounts_for_every_over_budget_history_candidate():
    agent, _ = _make_agent("complete-candidate-test", model=CaptureModel(context_size=1_400))
    history = [
        {"role": role, "content": letter * 4_000}
        for role, letter in (("user", "A"), ("assistant", "B"), ("user", "C"), ("assistant", "D"))
    ]
    agent.state.context.extend(session_to_msgs(history))
    await agent.reply(request_message(agent.state.context, "current"))

    manifest = agent.request_context_manifest
    decisions = [*manifest["included"], *manifest["excluded"]]
    history_ids = {
        entry["item_id"] for entry in decisions if entry["item_id"].startswith("session:")
    }
    assert history_ids == {f"session:{i}:block:0" for i in range(4)}
    assert manifest["excluded"]

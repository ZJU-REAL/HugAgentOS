"""Contributed hooks reach each assembled agent with isolated request state."""
from types import SimpleNamespace

import pytest
from core.foundation.harness.registry import register_hook_factory
from core.foundation.harness.registry import extension_points
from core.foundation.harness.hooks import Decision, HookRejected, HookSpec, HookStage, Invocation
from core.agent.assembly.capability_selection import CapabilitySelection
from core.agent.assembly.request import AgentRequest
from core.agent.assembly.construction.middleware_stack import middleware_stack
from core.agent.assembly.scope import AssemblyScope
from core.agent.assembly.tools.assembled import AssembledTools
from tests.db_support import share_session


@pytest.mark.asyncio
async def test_factory_hooks_reach_each_agent(db_session, monkeypatch):
    share_session(monkeypatch, db_session)
    monkeypatch.setattr(extension_points.registration_state(), 'hook_factories', [])
    requests, called = [], []
    def factory(request):
        requests.append(request.run_id)
        def guard(invocation):
            called.append(request.run_id)
            return Decision.reject("policy denied")
        yield HookSpec("module-guard", HookStage.BEFORE_TOOL, guard)
    register_hook_factory(factory)
    register_hook_factory(factory)
    buses = []
    for run_id in ("first", "second"):
        runtime = await middleware_stack(
            AgentRequest(run_id=run_id), AssemblyScope(), CapabilitySelection(),
            AssembledTools(interactive=True), SimpleNamespace(model="test"), model_pinned=False)
        bus = runtime.hooks.bus
        # Isolate persistent event/usage recording; execute the real hook policy.
        from core.foundation.harness.events import EventSink
        bus.event_sink = EventSink()
        bus.usage_recorder = None
        with pytest.raises(HookRejected, match="policy denied"):
            await bus.enforce(Invocation.create(run_id=run_id, stage=HookStage.BEFORE_TOOL, operation_name="test"))
        buses.append(bus)
    assert requests == ["first", "second"]
    assert called == ["first", "second"]
    assert buses[0] is not buses[1]

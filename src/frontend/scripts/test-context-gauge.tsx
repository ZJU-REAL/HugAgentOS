import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server';
import { t } from '../src/i18n';
import { ContextGauge } from '../src/components/chat/ContextGauge';
import { useContextUsageView } from '../src/components/chat/useContextUsageView';

// eslint-disable-next-line react-refresh/only-export-components -- SSR probe for the shared hook, not a production component.
function ViewProbe() {
  return <pre>{JSON.stringify(useContextUsageView())}</pre>;
}
import { useChatStore, useModelCapabilitiesStore } from '../src/stores';
import { parseContextUsageSnapshot } from '../src/utils/contextUsage';

const snapshot = parseContextUsageSnapshot({
  schema_version: 'context-usage.v2', source: 'provider', exact: true,
  prompt_tokens: 1100, completion_tokens: 100, used_tokens: 1200,
  context_window: 1000, model_provider_id: 'p1',
  breakdown: { messages: 1200, tools: 0, thinking: 0, files: 0, system: 0, input: 0 },
})!;
useChatStore.setState({
  currentChatId: 'gauge-audit', contextUsages: { 'gauge-audit': snapshot },
  store: { chats: { 'gauge-audit': { id: 'gauge-audit', messages: [
    { uid: 'a1', role: 'assistant', content: 'answer', ts: 1 },
  ] } } } as never,
});
useModelCapabilitiesStore.setState({
  selectedModelProviderId: 'p1',
  capabilities: { ...useModelCapabilitiesStore.getState().capabilities,
    user_selectable_models: [{ provider_id: 'p1', model_name: 'demo', context_length: 1000 }],
  } as never,
});
// SSR reads the initial store snapshot. Pin it to this fixture for both stores.
Object.assign(useChatStore.getInitialState(), useChatStore.getState());
Object.assign(useModelCapabilitiesStore.getInitialState(), useModelCapabilitiesStore.getState());
assert.ok(renderToStaticMarkup(<ContextGauge />).includes(t('上下文占用 {pct}%', { pct: 120 })));
useModelCapabilitiesStore.setState({
  selectedModelProviderId: null,
  capabilities: { ...useModelCapabilitiesStore.getState().capabilities,
    user_model_switch_enabled: false, user_selectable_models: [], main_context_length: 10000,
  },
});
Object.assign(useModelCapabilitiesStore.getInitialState(), useModelCapabilitiesStore.getState());
assert.equal(renderToStaticMarkup(<ContextGauge />), '', 'a roomy context takes no space in the composer');
// An admin can resize the same provider; its old snapshot must not pin the window.
useModelCapabilitiesStore.setState({
  selectedModelProviderId: 'p1',
  capabilities: { ...useModelCapabilitiesStore.getState().capabilities,
    user_model_switch_enabled: true,
    user_selectable_models: [{ provider_id: 'p1', model_name: 'demo', context_length: 2000 }],
  } as never,
});
Object.assign(useModelCapabilitiesStore.getInitialState(), useModelCapabilitiesStore.getState());
assert.ok(renderToStaticMarkup(<ContextGauge />).includes(t('上下文占用 {pct}%', { pct: 60 })));
// No configured window anywhere (old model row, no snapshot window): the
// composer shows no guessed "almost full" chip, even for a model whose name
// the old regex table knew (claude → 200k).
const unknownSnapshot = parseContextUsageSnapshot({
  schema_version: 'context-usage.v2', source: 'provider', exact: true,
  prompt_tokens: 290000, completion_tokens: 10000, used_tokens: 300000,
  context_window: 0, model_provider_id: 'p2',
  breakdown: { messages: 300000, tools: 0, thinking: 0, files: 0, system: 0, input: 0 },
})!;
useChatStore.setState({ contextUsages: { 'gauge-audit': unknownSnapshot } });
Object.assign(useChatStore.getInitialState(), useChatStore.getState());
useModelCapabilitiesStore.setState({
  selectedModelProviderId: 'p2',
  capabilities: { ...useModelCapabilitiesStore.getState().capabilities,
    user_model_switch_enabled: true,
    user_selectable_models: [{ provider_id: 'p2', model_name: 'claude-sonnet', display_name: 'Claude', context_length: 0 }],
  } as never,
});
Object.assign(useModelCapabilitiesStore.getInitialState(), useModelCapabilitiesStore.getState());
assert.equal(renderToStaticMarkup(<ContextGauge />), '', 'an unknown window shows no guessed percentage');
const lastView = JSON.parse(renderToStaticMarkup(<ViewProbe />).replace(/^<pre>|<\/pre>$/g, '').replace(/&quot;/g, '"'));
assert.ok(lastView, 'the run monitor still gets a view');
assert.equal(lastView.window, null, 'no window is guessed from the model name');
assert.equal(lastView.pct, null);
assert.equal(lastView.level, null);
assert.equal(lastView.breakdown.total, 300000, 'the used token count is still reported');
console.log('context gauge tests passed');

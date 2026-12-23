/**
 * 知识库命中片段的配图：中间任何一环把 images 吃掉，界面只是"没有图"——不会报错，
 * 只会被当成"这篇文档没图"。
 */
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server';

import { installDomGlobals } from './lib/ts-test-helpers';
installDomGlobals();
const { getCitationOutputSlice } = await import('../src/utils/citations');
const { extractAssetRefs, resolveAssetUrl } = await import('../src/components/kb/kbAssets');
const { renderRetrieveLocalKB } = await import('../src/components/tool/renderers/KBRenderer');

const ASSET_URL = '/api/v1/catalog/kb/assets/abc123';
const images = [{ asset_id: 'abc123', url: ASSET_URL, caption: '柱状图：Q4 最高' }];
const output = (extra: Record<string, unknown> = {}) => ({
  available_kbs: [{ kb_id: 'kb1', name: '年报库' }],
  items: [{ id: 'chunk_1', title: '2026 年报', content: '第四季度营收创新高。', kb_id: 'kb1', score: 0.91, ...extra }],
});
const render = (value: unknown) => renderToStaticMarkup(renderRetrieveLocalKB(value as never, () => {}) as React.ReactElement);

// 入库时写的是带 /api 前缀的相对链接，不能再叠一层前缀；重复的链接只算一次。
assert.equal(resolveAssetUrl(ASSET_URL), ASSET_URL);
const refs = extractAssetRefs(`见 ![](${ASSET_URL}) 图。重复的 ![](${ASSET_URL})`);
assert.deepEqual(refs.map((ref) => ref.url), [ASSET_URL]);

// 点开引用时还原出来的整条 item 必须带着 images，渲染器才画得出缩略图。
const slice = getCitationOutputSlice(
  { id: 'e1', tool_name: 'retrieve_local_kb', tool_id: 'call_1', title: '', url: '', snippet: '', source_type: 'knowledge_base', item_index: 0 },
  [{ id: 'call_1', name: 'retrieve_local_kb', output: JSON.stringify(output({ images })) } as never],
);
const html = render(slice.output);
assert.ok(html.includes(`src="${ASSET_URL}"`), html);
assert.ok(html.includes('柱状图：Q4 最高'), '图注没带上');

// 历史命中没有结构化 images，退回从正文抠链接；没有图时不能多出一个空容器。
assert.ok(render(output({ content: `见 ![](${ASSET_URL})` })).includes(`src="${ASSET_URL}"`));
assert.ok(!render(output()).includes('jx-kbAssetThumbs'));
console.log('KB asset thumbnail tests passed');

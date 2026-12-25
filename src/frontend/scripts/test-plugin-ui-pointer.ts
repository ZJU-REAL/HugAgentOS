/**
 * 插件 UI 字段映射求值器：插件的 map 是数据，不是代码。求值器必须是白名单解析器——
 * 认得的形状才求值，其余一律返回 undefined。
 */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { readNumber, readPointer, readRecords, readText, resolveParams, unwrap } from '../src/plugin-ui/pointer';

{
  const data = { 名称: '锂电池', 产业链概况: { 企业数量: 1280 }, items: [{ 标题: 'A' }, { 标题: 'B' }] };
  assert.equal(readPointer(data, '$'), data);
  assert.equal(readNumber(data, '$.产业链概况.企业数量'), 1280);
  assert.equal(readRecords(data, '$.items[]').length, 2);
  assert.deepEqual(readPointer(data, '$.items[].标题'), ['A', 'B']);
  assert.equal(readText(data, ['$.没有', '$.名称']), '锂电池', '多候选取第一个命中');
}

// 越界写法一律不解析（安全底线）：下标、表达式、语句注入、空段、原型链。
{
  const data = { items: [{ a: 1 }], a: [{}], 'items[0]': 'literal key' };
  for (const spec of [
    '$.items[0]', '$.items[0].a', '$.a + 1', '${constructor}', '$.a; fetch("//x")',
    'items', '$..a', '$.', '$.a[]extra', '$.constructor', '$.__proto__',
  ]) {
    assert.equal(readPointer(data, spec), undefined, `拒绝越界写法 ${spec}`);
  }
  const polluted = Object.create({ polluted: true }) as Record<string, unknown>;
  assert.equal(readPointer(polluted, '$.polluted'), undefined, '不读原型链属性');
}

// 上游信封：多层嵌套 + JSON 字符串；没有信封时原样返回。
{
  const keys = ['result', '结果', '数据'];
  const wrapped = { result: JSON.stringify({ 结果: { 数据: { 名称: '整车' } } }) };
  assert.equal(readText(unwrap(wrapped, keys), '$.名称'), '整车');
  assert.equal(readText(unwrap({ result: { 名称: '一层' } }, keys), '$.名称'), '一层');
  const plain = { 名称: '直给' };
  assert.equal(unwrap(plain, keys), plain);
}

// 上游数字常带装饰。
for (const [value, expected] of [['1,234', 1234], ['23.5%', 23.5], ['12亿元', 12], ['暂无', undefined], [42, 42]]) {
  assert.equal(readNumber({ v: value }, '$.v'), expected);
}

// actions 的三个作用域各取各的，缺席时略过参数。
{
  const root = { id: 'root' };
  const spec = { root: '$root.id', node: '$node.id', item: '$item.id', bare: '$.id', literal: 'province' };
  assert.deepEqual(resolveParams(spec, { root, node: { id: 'node' }, item: { id: 'item' } }), {
    root: 'root', node: 'node', item: 'item', bare: 'root', literal: 'province',
  });
  assert.ok(!('node' in resolveParams(spec, { root })));
}

// 真实清单 × 生产端载荷形状（线上事故"产业链画布只剩根节点"）：清单里的指针猜错任何一个，
// 树就只剩根节点，所以直接加载 plugin.json 来验。字段名以 MCP 生产端（impl_chain.py）为准。
{
  // npm script 固定以 src/frontend 为 cwd
  const manifest = JSON.parse(readFileSync('../backend/extensions/plugins/marketplace/industry-knowledge-center/plugin.json', 'utf-8'));
  const canvas = manifest.extensions['org.hugagent'].ui.contributes.canvas_views[0];
  const { map } = canvas;
  const data = unwrap({
    result: {
      产业链概况: { 产业链ID: 'industry_humanoid', 名称: '人形机器人' },
      产业链图谱: {
        名称: '人形机器人',
        下级环节: [
          { 名称: '上游核心零部件', 下级环节: [{ 名称: '伺服电机', 节点ID: 'node_a1', 企业数: 128 }] },
          { 名称: '下游整机', 节点ID: 'node_b1', 企业数: 56 },
        ],
      },
    },
  }, canvas.unwrap);
  const root = readPointer(data, map.root);
  assert.equal(readText(data, map.title), '人形机器人');
  assert.equal(readText(root, map.label), '人形机器人');
  const level1 = readRecords(root, map.children);
  assert.equal(level1.length, 2);
  const [leaf] = readRecords(level1[0], map.children);
  assert.equal(readText(leaf, map.node_id), 'node_a1');
  assert.equal(readNumber(leaf, map.badge), 128);

  const action = canvas.actions[0];
  const params = resolveParams(action.params, { root: data, node: leaf });
  assert.equal(params.chainId, 'industry_humanoid');
  assert.equal(params.nodeId, 'node_a1');

  // 钻取面板：provider（ui_data.node_companies）归一化后的固定形状。
  const result = action.result.map;
  const companies = {
    items: [{ id: 'c1', name: '某某公司', labels: ['专精特新', '高新技术'], belong_area: '华东地区', detail_url: 'https://example.com/c1' }],
    pagination: { page: 1, page_size: 10, total_items: 128, total_pages: 13 },
  };
  const [company] = readRecords(companies, result.items);
  assert.deepEqual([result.title, result.region, result.link].map((spec) => readText(company, spec)),
    ['某某公司', '华东地区', 'https://example.com/c1']);
  assert.deepEqual(readPointer(company, result.tags), ['专精特新', '高新技术']);
  assert.equal(readNumber(companies, result.total), 128);
  assert.equal(readNumber(companies, result.total_pages), 13);
}
console.log('plugin UI pointer tests passed');

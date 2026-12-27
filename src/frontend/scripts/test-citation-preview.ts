/** Citation cards read tool results as titles, text and fields: no markup, raw JSON or internal names. */
import assert from 'node:assert/strict';
import { citedRecord, hasPlaceholderTitle, previewCitation, previewRecord, readPage, readPassage } from '../src/utils/citationPreview';
import { parseDatabaseResult } from '../src/utils/databaseResult';

const cite = (extra: Record<string, unknown> = {}) => ({
  id: 'e7', tool_name: 'query_orders', title: 'query_orders 结果', url: '', snippet: '', source_type: 'unknown', item_index: 0, ...extra,
}) as never;

// A search hit repeats its title and starts with a byline; both leave the text.
const news = readPassage('# 投资保持增长\n来源：示例新闻\n作者：某人\n2026-12-02 13:09\n全文第一句，**重点**见[这里](https://x.y)。', '投资保持增长');
assert.deepEqual(news, { heading: '', text: '全文第一句，重点见这里。', source: '示例新闻', date: '2026-12-02' });
assert.equal(readPassage('# 标题\n2026-12-20 06:08:15 来源: 示例网 北京 举报\n正文', '标题').source, '示例网');
// A sentence that merely opens with a date is text, not a byline.
assert.equal(readPassage('2026-12-20 公司发布了年度报告。').text, '2026-12-20 公司发布了年度报告。');
assert.equal(readPassage('### 三、支持设备更新\n\n| 地区 | 金额 |\n|---|---|\n| 甲 | 1 |').heading, '三、支持设备更新');
assert.equal(readPassage('### 三\n| 地区 | 金额 |\n|---|---|\n| 甲 | 1 |').text, '地区  金额 甲  1');
assert.equal(readPage('标题\n首页\n订阅\n这是正文的第一句话，长度足够让人看出它不是菜单上的一个栏目名称。', '标题').startsWith('这是正文'), true);

// The entry is found by its own anchor, wherever the tool nests its list.
const output = JSON.stringify({ window: {}, groups: { records: [{ order_no: 'A' }, { order_no: 'B', cite_id: 'e7' }] } });
assert.equal((citedRecord(cite(), output) as { order_no: string }).order_no, 'B');
assert.equal((citedRecord(cite({ item_index: 1 }), { rows: [{ a: 1 }, { a: 2 }] }) as { a: number }).a, 2);

const order = previewRecord({ id: 'x1', customer: '北方机械', amount: 15900, cite_id: 'e7', tags: [1] });
assert.deepEqual(order.fields, [['customer', '北方机械'], ['amount', 15900], ['id', 'x1']]);
const hit = previewRecord({ _index: 'daily', _source: { report_title: '日报', region: '华东', issue: 3, summary: '长文' } }, true);
assert.equal(hit.title, '日报');
assert.deepEqual(hit.fields.map(([name]) => name), ['region', 'issue', 'summary']);
assert.deepEqual(previewRecord({ audit: { total: 27 }, tools: { failed: 4 } }).fields, [['audit.total', 27], ['tools.failed', 4]]);
// Without the call, the snippet is JSON cut at 500 characters: its text is still readable.
assert.equal(previewRecord('{"url": "https://a.b", "title": "某页", "result": "正文\\n第二').text, '正文 第二');
assert.equal(previewRecord('{"rows": [[1, 2').text, '');
const cut = { result: '{"total": 8, "hits": [{"_index": "daily", "_source": {"report_title": "日报", "issue": 3, "body": "没有说完' };
const first = previewCitation(cite({ item_index: 0 }), cut).preview;
assert.deepEqual([first.title, first.fields, first.text], ['日报', [['issue', 3]], '']);
assert.equal(previewCitation(cite({ item_index: 2 }), cut).preview.title, '', 'never show another entry in place of the cited one');

const columns = '{"table": "orders", "columns": [{"name": "id", "type": "integer"}, {"name": "created_at", "type": "date"}, {"na';
assert.deepEqual(previewRecord(columns).fields, [], 'fields of different entries must not be mixed into one');
assert.equal(previewRecord(columns).title, '');
assert.equal(previewCitation(cite({ item_index: 2 }), '普通文字摘要').preview.text, '普通文字摘要');

assert.equal(hasPlaceholderTitle(cite()), true);
assert.equal(hasPlaceholderTitle(cite({ title: '年报' })), false);

assert.deepEqual(parseDatabaseResult({ indices: [{ index: 'daily', docs: 12, size: '3mb', health: 'green' }] })!.rows, [['daily', 12, '3mb']]);
assert.deepEqual(parseDatabaseResult({ indices: { daily: [{ field: 'title', type: 'text' }] } })!.rows, [['title', 'text']]);
console.log('citation preview tests passed');

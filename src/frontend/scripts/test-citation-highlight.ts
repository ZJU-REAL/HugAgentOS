/**
 * 引用命中定位，盯两类线上反馈：
 *  1. 「高亮只涂前面几百字」—— 前缀探针的长度被当成了高亮长度；
 *  2. 「高亮的内容跟实际引用的不相关」—— 整体型锚点的 snippet 就是正文开头的截断，
 *     命中必然落在 index 0。这类退化命中一律不画高亮。
 */
import assert from 'node:assert/strict';
import { findCitedRange, findCitedHighlight } from '../src/utils/highlight';

const LEAD = '前言部分'.repeat(60); // 240 字无关正文，保证命中不在开头
const assertRange = (text: string, snippet: string, cited: string) => {
  const start = text.lastIndexOf(cited);
  const range = findCitedRange(text, snippet);
  assert.equal(range?.[0], start);
  assert.ok(range![1] - start >= cited.length * 0.98 && range![1] <= start + cited.length, `${range}`);
  assert.deepEqual(findCitedHighlight(text, snippet), range);
};

// 990 字的引用必须整段圈住，而不是只圈 200 字探针。
const long = '这是被引用的核心论述。'.repeat(90);
assertRange(`${LEAD}\n\n${long}\n\n${'后续无关内容。'.repeat(100)}`, long, long);

// 正文里有换行/缩进、片段尾部带省略号，仍要贴到片段末尾。
const spaced = '第一句话说明背景。\n    第二句给出数据。\n第三句下结论收尾。';
assertRange(`${LEAD}\n${spaced}\n${'尾巴'.repeat(100)}`, '第一句话说明背景。 第二句给出数据。 第三句下结论收尾。……', spaced);

// 开头重复时挑贴得最长的那个落点，而不是第一个。
const repeated = '同样的开头后面才是真正被引用的那一大段论述内容。';
assertRange(`${LEAD}同样的开头到此为止。${'中间'.repeat(80)}${repeated}`, repeated, repeated);

// 退化命中：片段是正文开头的截断，或约等于整条记录。定位仍成功（找命中记录要用），但不高亮。
const record = '结果开头这一段。'.repeat(400);
for (const snippet of [record.slice(0, 500), record]) {
  assert.ok(findCitedRange(record, snippet));
  assert.equal(findCitedHighlight(record, snippet), null);
}
for (const snippet of ['', '前言', '完全不存在的引用片段内容']) assert.equal(findCitedRange(LEAD, snippet), null);
console.log('citation highlight tests passed');

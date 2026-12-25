import assert from 'node:assert/strict';
import { resolveToolCapability } from '../src/utils/toolCapability';
import { collectTurnCapabilities } from '../src/components/monitor/runMonitorData';

const search = { id: 'search', name: 'Search', icon: '/search.svg', tools: ['search_web'] };
const catalog = { skills: [{ id: 'writer', name: 'Writing', icon: '/skill.svg' }], mcp: [search] };
const plugins = [{ slug: 'office', install_id: 'install-office', name: 'Office', icon: '/office.svg', skills: ['plugin-writer'], mcp: ['office-mcp'], tools: ['office_tool'] }];
type Tool = Parameters<typeof resolveToolCapability>[0];

const icons: [Tool, string | undefined][] = [
  [{ name: 'load_skill', input: { skill_name: 'writer' } }, '/skill.svg'],
  [{ name: 'load_skill', output: JSON.stringify({ skill_id: 'writer' }) }, '/skill.svg'],
  [{ name: 'view_text_file', input: { file_path: '/workspace/skills/writer/SKILL.md' } }, '/skill.svg'],
  [{ name: 'view_text_file', input: { file_path: '/workspace/skills/writer/README.md' } }, undefined],
  [{ name: 'view_text_file', input: { file_path: '/tmp/unknown/SKILL.md' } }, undefined],
  [{ name: 'load_skill', input: { skill_name: 'plugin-writer' } }, '/office.svg'],
  [{ name: 'load_plugin', input: { plugin: 'install-office' } }, '/office.svg'],
  [{ name: 'office_tool' }, '/office.svg'],
  [{ name: 'search_web' }, '/search.svg'],
  [{ name: 'bash' }, undefined],
];
for (const [tool, icon] of icons) assert.equal(resolveToolCapability(tool, catalog, plugins)?.icon, icon, JSON.stringify(tool));
const ambiguous = { ...catalog, mcp: [search, { ...search, id: 'other' }] };
assert.equal(resolveToolCapability({ name: 'search_web' }, ambiguous, plugins), null, 'ambiguous ownership must not pick an arbitrary logo');

// Run monitor capability card: reading SKILL.md through a shell or file tool counts as loading that skill.
const lookup = { resolveTool: (tool: Tool) => resolveToolCapability(tool, catalog, plugins), connectors: [] };
const skill = '/workspace/skills/writer/SKILL.md';
const bash = (command: string) => ({ name: 'Bash', input: { command } });
const loads: [object[], string[]][] = [
  [[{ name: 'load_skill', input: { file_path: skill } }, bash(`cat ${skill} | head -5`)], ['skill:writer']],
  [[{ name: 'pa_read_file', input: { path: '/workspace/skills/plugin-writer/SKILL.md' } }], ['plugin:office']],
  [[bash(`sed -n 1,40p '${skill}' && cat /workspace/skills/plugin-writer/SKILL.md`)], ['skill:writer', 'plugin:office']],
  [[bash('cat ~/project/notes/SKILL.md'), bash('cat /workspace/skills/writer/README.md')], []],
  [[{ name: 'Write', input: { file_path: skill } }], []],
  [[{ name: 'Task', input: {}, subSteps: [{ kind: 'tool', ...bash(`cat ${skill}`) }] }], ['skill:writer']],
];
for (const [toolCalls, expected] of loads) {
  const messages = [{ role: 'user', content: 'go' }, { role: 'assistant', content: '', toolCalls }] as never;
  assert.deepEqual(collectTurnCapabilities(messages, lookup).map((item) => `${item.kind}:${item.id}`), expected);
}
console.log('tool capability tests passed');

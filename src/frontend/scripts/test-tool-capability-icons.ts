import assert from 'node:assert/strict';
import { resolveToolCapability } from '../src/utils/toolCapability';
import { collectTurnCapabilities } from '../src/components/monitor/runMonitorData';
const catalog = { skills: [{ id: 'writer', name: 'Writing', icon: '/skill.svg' }], mcp: [{ id: 'search', name: 'Search', icon: '/search.svg', tools: ['search_web'] }] };
const plugins = [{ slug: 'office', install_id: 'install-office', name: 'Office', icon: '/office.svg', skills: ['plugin-writer'], mcp: ['office-mcp'], tools: ['office_tool'] }];
assert.equal(resolveToolCapability({ name: 'load_skill', input: { skill_name: 'writer' } }, catalog, plugins)?.icon, '/skill.svg');
assert.equal(resolveToolCapability({ name: 'load_plugin', input: { plugin: 'office' } }, catalog, plugins)?.icon, '/office.svg');
assert.equal(resolveToolCapability({ name: 'search_web' }, catalog, plugins)?.kind, 'connector');
assert.equal(resolveToolCapability({ name: 'bash' }, catalog, plugins), null, 'Ordinary tools retain their category icon');
assert.equal(resolveToolCapability({ name: 'search_web' }, { ...catalog, mcp: [...catalog.mcp, { id: 'other', name: 'Other', tools: ['search_web'] }] }, plugins), null, 'Ambiguous tool ownership must not pick an arbitrary logo');
assert.equal(resolveToolCapability({ name: 'load_skill', input: { skill_name: 'missing' } }, catalog, plugins)?.id, 'missing', 'Unknown skill uses stable fallback');
assert.equal(resolveToolCapability({ name: 'load_plugin', input: { plugin: 'install-office' } }, catalog, plugins)?.icon, '/office.svg');
assert.equal(resolveToolCapability({ name: 'office_tool' }, catalog, plugins, { slug: 'office', icon: '/tool.svg' })?.icon, '/office.svg');
console.log('Tool capability icon resolution passed');

assert.equal(resolveToolCapability({ name: 'load_skill', input: { file_path: '/workspace/skills/writer/SKILL.md' } }, catalog, plugins)?.icon, '/skill.svg');
assert.equal(resolveToolCapability({ name: 'view_text_file', input: { file_path: '/workspace/skills/writer/SKILL.md' } }, catalog, plugins)?.icon, '/skill.svg');
assert.equal(resolveToolCapability({ name: 'view_text_file', input: { file_path: '/workspace/skills/writer/README.md' } }, catalog, plugins), null);
assert.equal(resolveToolCapability({ name: 'view_text_file', input: { file_path: '/tmp/unknown/SKILL.md' } }, catalog, plugins), null);
assert.equal(resolveToolCapability({ name: 'load_skill', output: JSON.stringify({ skill_id: 'writer' }) }, catalog, plugins)?.icon, '/skill.svg');

assert.equal(resolveToolCapability({ name: 'load_skill', input: { skill_name: 'plugin-writer' } }, catalog, plugins)?.icon, '/office.svg');
assert.equal(resolveToolCapability({ name: 'view_text_file', input: { file_path: '/skills/plugin-writer/SKILL.md' } }, catalog, plugins)?.icon, '/office.svg');
assert.equal(resolveToolCapability({ name: 'office_tool' }, catalog, plugins)?.icon, '/office.svg');
assert.equal(resolveToolCapability({ name: 'search_web' }, catalog, plugins)?.icon, '/search.svg');

// Run monitor capability card: a SKILL.md read through a shell or file-read tool counts as loading that skill.
const lookup = { resolveTool: (tool: Parameters<typeof resolveToolCapability>[0]) => resolveToolCapability(tool, catalog, plugins), connectors: [] };
const turn = (...toolCalls: Record<string, unknown>[]) => [
  { role: 'user', content: 'go' },
  { role: 'assistant', content: '', toolCalls },
] as unknown as Parameters<typeof collectTurnCapabilities>[0];
const ids = (...toolCalls: Record<string, unknown>[]) => collectTurnCapabilities(turn(...toolCalls), lookup).map((item) => `${item.kind}:${item.id}`);
assert.deepEqual(ids({ name: 'Bash', input: { command: 'cat /workspace/skills/writer/SKILL.md | head -5' } }), ['skill:writer']);
assert.deepEqual(ids({ name: 'Read', input: { file_path: '/workspace/skills/writer/SKILL.md' } }), ['skill:writer']);
assert.deepEqual(ids({ name: 'pa_read_file', input: { path: '/workspace/skills/plugin-writer/SKILL.md' } }), ['plugin:office']);
assert.deepEqual(ids({ name: 'pa_skill_read', input: { skill_id: 'writer' } }), ['skill:writer']);
assert.deepEqual(ids({ name: 'Bash', input: { command: "sed -n 1,40p '/workspace/skills/writer/SKILL.md' && cat /workspace/skills/plugin-writer/SKILL.md" } }), ['skill:writer', 'plugin:office']);
assert.deepEqual(ids({ name: 'Bash', input: { command: 'cat ~/project/notes/SKILL.md' } }), [], 'A SKILL.md outside the catalog is not a skill load');
assert.deepEqual(ids({ name: 'Bash', input: { command: 'ls /workspace/skills/writer/ && cat /workspace/skills/writer/README.md' } }), [], 'Only SKILL.md counts');
assert.deepEqual(ids({ name: 'Write', input: { file_path: '/workspace/skills/writer/SKILL.md' } }), [], 'Writing a skill is not loading it');
assert.deepEqual(ids({ name: 'load_skill', input: { file_path: '/workspace/skills/writer/SKILL.md' } }, { name: 'Bash', input: { command: 'cat /workspace/skills/writer/SKILL.md' } }), ['skill:writer'], 'Each skill appears once');
const subagent = { name: 'Task', input: {}, subSteps: [{ kind: 'tool', name: 'Bash', input: { command: 'cat /workspace/skills/writer/SKILL.md' } }] };
assert.deepEqual(ids(subagent), ['skill:writer'], 'Sub-agent reads count too');
console.log('Run monitor skill reads passed');

import type { Catalog, ChatMessage, ToolCall } from '../../types';
import type { CanvasArtifact } from '../../stores/canvasStore';
import { artifactOrigin } from '../../utils/artifactAccess';
import { extractArtifactOutputs } from '../../utils/fileParser';
import type { ToolCapability } from '../../utils/toolCapability';

export interface MonitorSubagent { tool: ToolCall; messageUid: string; isStreaming: boolean; }
type ToolRef = Pick<ToolCall, 'name' | 'input' | 'output'>;
interface CapabilityLookup { resolveTool: (tool: ToolRef) => ToolCapability | null; connectors: Pick<Catalog, 'mcp'>['mcp']; }

const SKILL_FILE_READERS = new Set(['Bash', 'bash', 'pa_bash', 'Read', 'read_file', 'pa_read_file']);
const SKILL_FILE_PATH = /[^\s'"`;|&<>()]*\/[^\s'"`;|&<>()/]+\/SKILL\.md(?![\w.])/g;
const skillReadCache = new WeakMap<object, ToolRef[]>();

export function collectSubagents(messages: ChatMessage[] | undefined): MonitorSubagent[] {
  const result: MonitorSubagent[] = [];
  for (const m of messages || []) {
    if (m.role !== 'assistant') continue;
    for (const tool of m.toolCalls || []) {
      if (tool.name === 'call_subagent' && tool.id) result.push({ tool, messageUid: m.uid, isStreaming: !!m.isStreaming });
    }
  }
  return result;
}

function toArtifact(raw: Record<string, unknown>, chatId?: string): CanvasArtifact {
  const name = String(raw.name || raw.filename || '').split(/[\\/]/).pop() || String(raw.file_id);
  const artifact = { ...raw, file_id: String(raw.file_id), name, url: typeof raw.url === 'string' ? raw.url : '', chat_id: typeof raw.chat_id === 'string' ? raw.chat_id : chatId } as CanvasArtifact;
  return { ...artifact, origin: artifactOrigin(artifact) };
}

export function collectFiles(messages: ChatMessage[] | undefined, chatId?: string): { input: CanvasArtifact[]; output: CanvasArtifact[] } {
  const input = new Map<string, CanvasArtifact>();
  const output = new Map<string, CanvasArtifact>();
  const collect = (value: unknown) => {
    for (const raw of extractArtifactOutputs(value)) {
      const artifact = toArtifact(raw, chatId);
      output.delete(artifact.file_id);
      output.set(artifact.file_id, artifact);
    }
  };
  for (const m of messages || []) {
    if (m.role === 'user') {
      for (const att of m.attachments || []) {
        if (att.file_id) input.set(att.file_id, toArtifact({ file_id: att.file_id, origin: att.origin, name: att.name, url: att.download_url || `/files/${att.file_id}`, mime_type: att.mime_type }, chatId));
      }
      continue;
    }
    for (const tool of m.toolCalls || []) {
      if (tool.status != null && tool.status !== 'success') continue;
      if (tool.name !== 'pin_to_workspace') collect(tool.output);
      for (const step of tool.subSteps || []) if (step.kind === 'tool' && step.status === 'success') collect(step.output);
    }
  }
  return { input: [...input.values()], output: [...output.values()] };
}

export function countToolCalls(messages: ChatMessage[] | undefined): { calls: number; failed: number } {
  let calls = 0, failed = 0;
  for (const m of messages || []) {
    for (const tool of m.toolCalls || []) {
      calls += 1; if (tool.status === 'error') failed += 1;
      for (const step of tool.subSteps || []) {
        if (step.kind !== 'tool') continue;
        calls += 1; if (step.status === 'error') failed += 1;
      }
    }
  }
  return { calls, failed };
}

export function cachePerTool(resolve: CapabilityLookup['resolveTool']): CapabilityLookup['resolveTool'] {
  const resolved = new WeakMap<object, ToolCapability | null>();
  return (tool) => {
    let hit = resolved.get(tool);
    if (hit === undefined) { hit = resolve(tool); resolved.set(tool, hit); }
    return hit;
  };
}

function skillReadsOf(tool: ToolRef): ToolRef[] {
  const cached = skillReadCache.get(tool);
  if (cached) return cached;
  const input = tool.input && typeof tool.input === 'object' ? (tool.input as Record<string, unknown>) : {};
  let refs: ToolRef[] = [];
  if (tool.name === 'pa_skill_read') {
    if (typeof input.skill_id === 'string' && input.skill_id.trim()) refs = [{ name: 'load_skill', input: { skill_id: input.skill_id } }];
  } else if (SKILL_FILE_READERS.has(tool.name)) {
    const text = [input.command, input.file_path, input.path].filter((v): v is string => typeof v === 'string').join('\n');
    refs = [...new Set(text.match(SKILL_FILE_PATH) || [])].map((file_path) => ({ name: 'view_text_file', input: { file_path } }));
  }
  skillReadCache.set(tool, refs);
  return refs;
}

/** Skills, plugins and connectors used anywhere in the conversation, in first-use order: earlier turns stay in the agent's context. */
export function collectSessionCapabilities(messages: ChatMessage[] | undefined, lookup: CapabilityLookup): Array<ToolCapability & { explicit: boolean }> {
  const result = new Map<string, ToolCapability & { explicit: boolean }>();
  const add = (cap: ToolCapability | null, explicit: boolean) => {
    if (!cap?.name) return;
    const key = `${cap.kind}:${cap.id || cap.name}`;
    const existing = result.get(key);
    // A capability the agent called first and the user picks later counts as picked, in its original position.
    if (!existing || (explicit && !existing.explicit)) result.set(key, { ...cap, explicit });
  };
  const addPicked = (tool: ToolRef, token: string, name: string) => {
    const cap = lookup.resolveTool(tool);
    add(cap && cap.name === token ? { ...cap, name } : cap, true);
  };
  const addTool = (tool: ToolRef) => {
    add(lookup.resolveTool(tool), false);
    for (const read of skillReadsOf(tool)) add(lookup.resolveTool(read), false);
  };

  for (const m of messages || []) {
    if (m.role === 'user') {
      if (m.skillName) { const token = m.skillId || m.skillName; addPicked({ name: 'load_skill', input: { skill_name: token } }, token, m.skillName); }
      if (m.pluginName) { const token = m.pluginId || m.pluginName; addPicked({ name: 'load_plugin', input: { plugin: token } }, token, m.pluginName); }
      if (m.connectorName) {
        const bare = m.connectorName.replace(/\s*MCP$/i, '');
        const conn = lookup.connectors.find((i) => i.id === m.connectorId) ?? lookup.connectors.find((i) => i.name === m.connectorName || i.name === bare);
        add({ kind: 'connector', id: conn?.id || m.connectorId || m.connectorName, name: conn?.name || m.connectorName, icon: conn?.icon }, true);
      }
      continue;
    }
    if (m.role !== 'assistant') continue;
    for (const tool of m.toolCalls || []) {
      addTool(tool);
      for (const step of tool.subSteps || []) if (step.kind === 'tool' && step.name) addTool(step as ToolRef);
    }
  }
  return [...result.values()];
}

import { useEffect, useMemo, useState } from 'react';
import { useAgentStore, type UserAgentItem } from '../../stores/agentStore';
import { listSpaceEntries, listSpaceRoots } from '../myspace/spaceFilesApi';

export interface MentionAction {
  id: 'files' | 'plan' | 'workflow' | 'loop';
  name: string;
  active?: boolean;
}

export interface MentionFile { space: string; path: string; name: string }

export type MentionCandidate =
  | { kind: 'agent'; agent: UserAgentItem }
  | { kind: 'file'; file: MentionFile }
  | { kind: 'action'; action: MentionAction };

const ROOT_AGENTS = 4;
const FILE_LIMIT = 4;

/** 敲 @ 时的候选：智能体、我的空间里的文件、以及几种处理方式。继续打字就是搜索。 */
export function useAgentMention(input: string, actions: MentionAction[], { agentsAllowed, filesAllowed }: {
  agentsAllowed: boolean; filesAllowed: boolean;
}) {
  const { agents, fetchAgents } = useAgentStore();
  const [mentionVisible, setMentionVisible] = useState(false);
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [files, setFiles] = useState<MentionFile[]>([]);

  const query = useMemo(() => {
    const at = mentionVisible ? input.lastIndexOf('@') : -1;
    return at === -1 ? '' : input.slice(at + 1).trim().toLowerCase();
  }, [input, mentionVisible]);

  useEffect(() => {
    if (mentionVisible && agentsAllowed && agents.length === 0) void fetchAgents();
  }, [agents.length, agentsAllowed, fetchAgents, mentionVisible]);

  useEffect(() => {
    if (!mentionVisible || !filesAllowed) return;
    const abort = new AbortController();
    const timer = window.setTimeout(() => {
      void (async () => {
        const root = (await listSpaceRoots(abort.signal)).items[0];
        if (!root) return;
        const page = await listSpaceEntries(root.space_id, '', undefined, abort.signal, query || undefined);
        setFiles(page.entries.filter((entry) => !entry.is_directory).slice(0, FILE_LIMIT)
          .map((entry) => ({ space: root.space_id, path: entry.path, name: entry.name })));
      })().catch(() => { if (!abort.signal.aborted) setFiles([]); });
    }, query ? 200 : 0);
    return () => { abort.abort(); window.clearTimeout(timer); };
  }, [mentionVisible, filesAllowed, query]);

  const candidates = useMemo<MentionCandidate[]>(() => {
    const matches = (text: string) => !query || text.toLowerCase().includes(query);
    const agentRows = agentsAllowed
      ? agents.filter((agent) => matches(agent.name) || (!!query && matches(agent.description)))
        .slice(0, query ? undefined : ROOT_AGENTS)
      : [];
    const fileRows = filesAllowed ? files.filter((file) => matches(file.name)) : [];
    return [
      ...agentRows.map((agent) => ({ kind: 'agent' as const, agent })),
      ...fileRows.map((file) => ({ kind: 'file' as const, file })),
      ...actions.filter((action) => matches(action.name) || (!!query && action.id.includes(query)))
        .map((action) => ({ kind: 'action' as const, action })),
    ];
  }, [actions, agents, agentsAllowed, files, filesAllowed, query]);

  function handleInputChange(value: string, previous: string) {
    // 数 @ 的个数：不管新的 @ 插在哪里都能识别
    if ((value.match(/@/g) || []).length > (previous.match(/@/g) || []).length) {
      setMentionVisible(true);
      setSelectedIndex(0);
      return;
    }
    if (!mentionVisible) return;
    const at = value.lastIndexOf('@');
    if (at === -1 || value.slice(at + 1).includes(' ')) setMentionVisible(false);
    else setSelectedIndex(0);
  }

  /** 只管上下键；回车、Tab、Esc 由输入框处理。 */
  function handleKeyDown(event: React.KeyboardEvent) {
    if (!mentionVisible || candidates.length === 0) return;
    const step = event.key === 'ArrowDown' ? 1 : event.key === 'ArrowUp' ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    setSelectedIndex((index) => Math.max(0, Math.min(index + step, candidates.length - 1)));
  }

  return {
    mentionVisible, setMentionVisible, mentionQuery: query, candidates,
    selectedIndex: Math.min(selectedIndex, Math.max(candidates.length - 1, 0)), setSelectedIndex,
    handleInputChange, handleKeyDown,
  };
}

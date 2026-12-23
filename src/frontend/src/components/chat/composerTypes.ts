import type React from 'react';
import type { InstalledPluginItem, ReferencableChat } from '../../types';
import type { ChatCommand } from '../../utils/projectCommands';

/** What a conversation page hands down to its composer. */
export interface ComposerActions {
  inputRef: React.RefObject<HTMLTextAreaElement | null>;
  fileInputRef: React.RefObject<HTMLInputElement | null>;
  send: (text?: string) => void;
  abort?: () => void;
  activateQueuedMessage?: (chatId: string) => Promise<void>;
  discardQueuedMessage?: (chatId: string) => Promise<void>;
  continueLoop?: (chatId: string) => void;
  handleFileSelect: (e: React.ChangeEvent<HTMLInputElement>, ref: React.RefObject<HTMLInputElement | null>, draftKey?: string) => void;
  removeFile: (index: number, draftKey?: string) => void;
}

export interface InputAreaProps extends ComposerActions {
  /** The conversation this composer writes to; defaults to the enclosing conversation / current chat. */
  chatId?: string;
  /** Compact (side chat) composer: plain chat only — no project, mode, prompt hub or run target controls. */
  compact?: boolean;
  placeholder?: string;
  mobilePlaceholder?: string;
  disableMention?: boolean;
}

export type ComposerOptions = {
  disableMention: boolean;
  abort?: InputAreaProps['abort'];
  /** 压缩当前对话的上下文；运行中不可用。 */
  compactContext?: () => void;
  chatId: string;
  compact?: boolean;
};

interface SlashEntryBase {
  id: string;
  name: string;
  /** 右侧灰字：命令、未启用、时间 */
  extra?: string;
  description?: string;
}

/** `/` 菜单里的一项。 */
export type SlashEntry =
  | (SlashEntryBase & { kind: 'chat_action'; action: 'fork' })
  | (SlashEntryBase & { kind: 'command'; command: ChatCommand })
  | (SlashEntryBase & { kind: 'skill' })
  | (SlashEntryBase & { kind: 'plugin'; plugin: InstalledPluginItem })
  | (SlashEntryBase & { kind: 'chat'; chat: ReferencableChat });

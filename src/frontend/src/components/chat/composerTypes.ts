import type React from 'react';

export interface InputAreaProps {
  inputRef: React.RefObject<HTMLTextAreaElement | null>;
  fileInputRef: React.RefObject<HTMLInputElement | null>;
  /** The conversation this composer writes to; defaults to the enclosing conversation / current chat. */
  chatId?: string;
  /** Compact (side chat) composer: plain chat only — no project, mode, prompt hub or run target controls. */
  compact?: boolean;
  send: () => void;
  abort?: () => void;
  activateQueuedMessage?: (chatId: string) => Promise<void>;
  discardQueuedMessage?: (chatId: string) => Promise<void>;
  continueLoop?: (chatId: string) => void;
  handleFileSelect: (e: React.ChangeEvent<HTMLInputElement>, ref: React.RefObject<HTMLInputElement | null>, draftKey?: string) => void;
  removeFile: (index: number, draftKey?: string) => void;
  placeholder?: string;
  mobilePlaceholder?: string;
  rows?: number;
  disableMention?: boolean;

}


export type ComposerOptions = {
  disableMention: boolean;
  abort?: InputAreaProps['abort'];
  chatId: string;
  compact?: boolean;
};

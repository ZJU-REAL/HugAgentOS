import type { PlanCardProps } from '../chat/PlanCard';

/** One tool call as a share froze it (the stored record's wire names). */
export interface SharedToolCall {
  tool_id?: string;
  tool_name?: string;
  tool_display_name?: string;
  tool_args?: unknown;
  result?: unknown;
  status?: string;
  duration_ms?: number;
  subagent_name?: string;
  scope?: string;
  sub_steps?: Array<{ kind?: string; name?: string; displayName?: string; status?: string; text?: string }>;
}

export type SharedSegment = { type: 'text'; text: string } | { type: 'tool'; index: number };

export interface SharedToolRecord {
  tool_calls: SharedToolCall[];
  segments?: SharedSegment[] | null;
}

export interface SharedFile {
  file_id: string;
  name: string;
  mime_type?: string;
  size?: number;
}

export interface ShareMessageItem {
  role: 'user' | 'assistant';
  content: string;
  is_markdown?: boolean;
  created_at?: string | null;
  plan_data?: Omit<PlanCardProps, 'isStreaming'> | null;
  tool_record?: SharedToolRecord | null;
  files?: SharedFile[] | null;
}

export interface SharePayload {
  share_id: string;
  title: string;
  created_at: string;
  expires_at?: string | null;
  expiry_option?: '3d' | '15d' | '3m' | 'permanent';
  created_by_username?: string;
  items: ShareMessageItem[];
}

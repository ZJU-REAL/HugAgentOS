export interface PromptKind { key: string; label: string; builtin: boolean; visible?: boolean; preview?: string | null; description?: string }
export interface PromptVersion { id: string; kind: string; name: string; description: string; parts_count: number; is_active: boolean; updated_at?: string | null; updated_by?: string | null; /** 读到时的版本号；保存时带回去，别人先存过时后端回 409 */ revision?: number }
export interface PromptPart { part_id: string; display_name: string; content: string; sort_order: number; is_enabled: boolean }
export interface PromptVersionDetail extends PromptVersion { parts: PromptPart[] }
/** 桌面端等分类由后端按运行时装配后的预览 */
export interface AssembledPreview { prompt: string; bash_tool: string; conditional_parts: Record<string, string>; environment_source: string; preview_mode: string }

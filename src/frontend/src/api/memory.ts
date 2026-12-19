import type { MemoryItem, MemoryProfile, MemoryGraphRelation, OntologyAssetKind, OntologyTagOption } from '../types';
import { apiDelete, apiGet, apiPatch } from './core';

// ── Memory management API ───────────────────────────────────────

export async function getMemories(
  projectId?: string,
): Promise<{ enabled: boolean; items: MemoryItem[]; count: number }> {
  const url = projectId
    ? `/v1/memories?project_id=${encodeURIComponent(projectId)}`
    : '/v1/memories';
  return apiGet<{ enabled: boolean; items: MemoryItem[]; count: number }>(url);
}

export async function deleteMemory(memoryId: string, messageId?: string): Promise<void> {
  // `messageId` lets the backend drop the entry from the turn card that reported
  // it, so the transcript never keeps offering actions on a deleted memory.
  const qs = messageId ? `?message_id=${encodeURIComponent(messageId)}` : '';
  await apiDelete(`/v1/memories/${memoryId}${qs}`);
}

export async function deleteGraphRelation(relationId: string, messageId?: string): Promise<void> {
  const qs = messageId ? `?message_id=${encodeURIComponent(messageId)}` : '';
  await apiDelete(`/v1/memories/graph/${relationId}${qs}`);
}

export async function updateMemory(
  memoryId: string,
  text: string,
  messageId?: string,
): Promise<void> {
  await apiPatch(`/v1/memories/${memoryId}`, {
      text,
      message_id: messageId,
      operation_id: newOperationId(),
    });
}

/** L1 profile entries are addressed by field key rather than by a store id. */
export async function updateProfileField(
  key: string,
  text: string,
  messageId?: string,
): Promise<void> {
  await apiPatch('/v1/memories/profile/field', {
      key,
      text,
      message_id: messageId,
      operation_id: newOperationId(),
    });
}

export async function deleteProfileField(key: string, messageId?: string): Promise<void> {
  const params = new URLSearchParams({ key });
  if (messageId) params.set('message_id', messageId);
  await apiDelete(`/v1/memories/profile/field?${params.toString()}`);
}

export async function clearAllMemories(): Promise<void> {
  await apiDelete('/v1/memories');
}

export async function getMemoryProfile(workspaceId: string = 'default'): Promise<MemoryProfile> {
  return apiGet<MemoryProfile>(`/v1/memories/profile?workspace_id=${encodeURIComponent(workspaceId)}`);
}

export async function getMemoryGraph(
  limit: number = 30,
): Promise<{ enabled: boolean; relations: MemoryGraphRelation[]; count: number }> {
  return apiGet<{ enabled: boolean; relations: MemoryGraphRelation[]; count: number }>(`/v1/memories/graph?limit=${limit}`);
}

interface UserSettings {
  memory_enabled: boolean;
  memory_write_enabled: boolean;
  mem0_available: boolean;
  embedding_available: boolean;
  memory_available: boolean;
  reranker_enabled: boolean;
  reranker_available: boolean;
}

export async function getMemorySettings(): Promise<UserSettings> {
  return apiGet<UserSettings>('/v1/memories/settings');
}

export async function updateMemorySettings(memoryEnabled: boolean): Promise<void> {
  await apiPatch('/v1/memories/settings', { memory_enabled: memoryEnabled });
}

export async function updateMemoryWriteSettings(memoryWriteEnabled: boolean): Promise<void> {
  await apiPatch('/v1/memories/settings', { memory_write_enabled: memoryWriteEnabled });
}

export async function updateRerankerSettings(rerankerEnabled: boolean): Promise<void> {
  await apiPatch('/v1/memories/settings', { reranker_enabled: rerankerEnabled });
}

interface OntologySettings {
  allowed: boolean;
  ontology_enabled: boolean;
  ontology_pack_ids: string[];
  available: boolean;
  plugin_import_build_validation_forced: boolean;
  active_packs: Array<{ pack_id: string; version_id: string; version: string }>;
}

export async function getOntologySettings(): Promise<OntologySettings> {
  return {
    allowed: false,
    ontology_enabled: false,
    ontology_pack_ids: [],
    available: false,
    plugin_import_build_validation_forced: false,
    active_packs: [],
  };
}

export async function updateOntologySettings(_ontologyEnabled: boolean): Promise<void> {}

/** Tags from active Domain Packs that actually trigger workflows for this asset kind. */
export async function getOntologyTagOptions(_assetKind: OntologyAssetKind): Promise<OntologyTagOption[]> {
  return [];
}

function newOperationId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    crypto.getRandomValues(bytes);
  } else {
    // Last resort for environments without any Web Crypto surface. The value only has to be
    // unique per request — the backend treats it as an idempotency key, not as a secret.
    for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40; // version 4
  bytes[8] = (bytes[8] & 0x3f) | 0x80; // variant 10xx
  const hex: string[] = [];
  for (let i = 0; i < bytes.length; i += 1) hex.push(bytes[i].toString(16).padStart(2, '0'));
  return `${hex.slice(0, 4).join('')}-${hex.slice(4, 6).join('')}-${hex.slice(6, 8).join('')}-${hex.slice(8, 10).join('')}-${hex.slice(10, 16).join('')}`;
}

import type { EvolutionSummary } from '../types';
import { apiGet, apiPatch, apiPost } from './core';

export interface EvolutionContributionItem {
  candidate_id: string; target_kind: 'memory' | 'skill' | 'workflow' | 'ontology' | 'prompt';
  summary: string; status: string; risk_tier: string; your_episodes: number; total_evidence: number;
  created_at?: string | null;
}

interface EvolutionContributions {
  episodes: number; contributed_episodes: number; private_episodes: number; memory_written: number;
  candidates: EvolutionContributionItem[];
}

type EvolutionChangePreview =
  | { type: 'skill_document'; display_name: string; description: string; allowed_tools: string[]; content: string }
  | { type: 'skill_sequence'; display_name: string; description: string; allowed_tools: string[]; steps: string[]; ordering_constraints: Array<Record<string, unknown>> }
  | { type: 'memory_ops'; operations: Array<{ operation: string; text: string; reason: string; before?: unknown; after?: unknown }> }
  | Record<string, never>;

export interface MyEvolutionCandidate {
  candidate_id: string; target_kind: string; operation: string; summary: string; status: string;
  risk_tier: string; your_episodes: number; total_evidence: number; own_share: number;
  tool_sequence: string[]; action: string; action_label: string; action_effect: string;
  change: EvolutionChangePreview; created_at?: string | null;
}

export interface EvolutionPrefs {
  enabled: boolean; ontology_mode: 'none' | 'any' | 'specific'; ontology_pack_id: string;
  mechanisms: string[]; min_support: number; auto_approve_low_risk: boolean;
}

export interface OntologyPackOption { pack_id: string; name: string; active: boolean; }

export const getTurnSettlement = (messageId: string) => apiGet<EvolutionSummary>(`/v1/evolution/turns/${encodeURIComponent(messageId)}`);
export const getEvolutionContributions = () => apiGet<EvolutionContributions>('/v1/evolution/contributions');
export const getMyEvolutionCandidates = () => apiGet<{ candidates: MyEvolutionCandidate[]; own_evidence_threshold: number }>('/v1/evolution/my-candidates');
export const approveMyEvolutionCandidate = (candidateId: string) => apiPost<{ skill_id: string; scope: string; tools: string[] }>(`/v1/evolution/my-candidates/${encodeURIComponent(candidateId)}/approve`);
export const getEvolutionPrefs = () => apiGet<{ prefs: EvolutionPrefs; ontology_packs: OntologyPackOption[]; ontology_modes: string[] }>('/v1/evolution/prefs');
export const updateEvolutionPrefs = (patch: Partial<EvolutionPrefs>) => apiPatch<EvolutionPrefs>('/v1/evolution/prefs', patch);

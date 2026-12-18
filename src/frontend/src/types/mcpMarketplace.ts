import type { EditionMarketplaceItemFields } from '../editionMarketplaceTypes';

// ── MCP Marketplace ─────────────────────────────────────────────────────────
export interface McpMarketAuthField {
  key: string;
  label: string;
  target: 'header' | 'query' | 'url';
  name?: string;
  prefix?: string;
  required: boolean;
  secret: boolean;
  placeholder?: string;
  help_text?: string;
  doc_url?: string;
  methods?: string[];
}

/** auto: CIMD when available, else DCR · dcr: DCR only · manual: installer's own OAuth App ·
 *  admin_app: one administrator-registered OAuth App for everyone. */
export type McpOAuthRegistration = 'auto' | 'dcr' | 'manual' | 'admin_app';

export interface McpOAuthInspection {
  resource_metadata_found: boolean;
  authorization_server: string;
  issuer: string;
  pkce_s256: boolean;
  dcr: boolean;
  cimd: boolean;
  scopes_supported: string[];
  cimd_usable: boolean;
  cimd_unavailable_reason: string;
  callback_url: string;
  recommended_registration: McpOAuthRegistration;
  error: string;
}

interface McpMarketAuthMethod {
  id: string;
  type: 'none' | 'token' | 'oauth2';
  label: string;
  scopes?: string[];
  client_registration?: McpOAuthRegistration;
  admin_client_configured?: boolean;
  client_id_required?: boolean;
  client_secret_required?: boolean;
  help_text?: string;
}

export interface McpMarketAuthConfig {
  default_method: string;
  methods: McpMarketAuthMethod[];
  credential_mode: 'auto' | 'installer' | 'admin';
}

export interface McpMarketTool {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
}

export interface McpMarketItem extends EditionMarketplaceItemFields {
  slug: string;
  display_name: string;
  description: string;
  summary: string;
  user_intro: string;
  category: string;
  tags: string[];
  icon?: string;
  publisher_name: string;
  source: 'admin' | 'community';
  version: string;
  version_id: string;
  transport: 'streamable_http' | 'sse' | 'stdio';
  url_origin: string;
  auth_schema: McpMarketAuthField[];
  auth_config: McpMarketAuthConfig;
  requires_auth: boolean;
  credentials_managed_by_admin: boolean;
  supports_admin_credentials: boolean;
  curated?: boolean;
  /** Owning feature (e.g. "datasources"): edited there, not in the market editor. */
  managed_by?: string | null;
  requires_user_credentials: boolean;
  tools: McpMarketTool[];
  tool_count: number;
  tool_hash: string;
  listing_notice: {
    discovery_mode?: 'reviewed' | 'per_install';
    install_notice?: string;
    docs_url?: string;
  };
  status: 'active' | 'changed' | 'suspended';
  status_reason?: string;
  last_verified_at?: string | null;
  installed?: boolean;
  /** An enabled system-wide copy already serves every user. */
  system_provided?: boolean;
  deletable?: boolean;
  market_enabled?: boolean;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface McpMarketInstallResult {
  /** Global installs only: users whose private copy now gives way, and users who keep their own-credential copy. */
  private_copies?: { replaced: string[]; kept: string[] };
}

export interface McpMarketListResult {
  items: McpMarketItem[];
  categories: string[];
}

export interface McpMarketSubmission {
  submission_id: string;
  slug: string;
  source_server_id: string;
  owner_user_id: string;
  submitter_name: string;
  display_name: string;
  description: string;
  category: string;
  tags: string[];
  icon?: string;
  version: string;
  transport: 'streamable_http' | 'sse';
  url_origin: string;
  auth_schema: McpMarketAuthField[];
  auth_config: McpMarketAuthConfig;
  tool_count: number;
  tool_hash: string;
  listing_notice: Record<string, unknown>;
  note: string;
  status: 'pending' | 'approved' | 'rejected';
  review_note: string;
  reviewed_at?: string | null;
  created_at?: string | null;
  user_intro?: string;
  url?: string;
  tools?: McpMarketTool[];
}

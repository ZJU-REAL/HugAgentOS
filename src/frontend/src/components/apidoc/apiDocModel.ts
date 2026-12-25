import { EDITION_API_CATEGORY_RULES } from '../../toolEdition';
import { METHOD_OPTIONS } from '../../constants/routes';

export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };
export interface SchemaDefinition {
  $ref?: string; type?: string; format?: string; description?: string;
  properties?: Record<string, SchemaDefinition>; required?: string[]; items?: SchemaDefinition;
  anyOf?: SchemaDefinition[]; oneOf?: SchemaDefinition[]; allOf?: SchemaDefinition[];
  example?: JsonValue; default?: JsonValue; enum?: JsonValue[];
}
export interface ApiComponents { schemas?: Record<string, SchemaDefinition> }
interface ApiResponse { description?: string; content?: Record<string, { schema?: SchemaDefinition }> }
export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export interface OpenApiSchema {
  paths: Record<string, Record<string, OperationObject>>;
  components?: ApiComponents;
}

interface OperationObject {
  tags?: string[];
  summary?: string;
  description?: string;
  operationId?: string;
  parameters?: ParameterObject[];
  requestBody?: { content?: Record<string, { schema?: SchemaDefinition }> };
  responses?: Record<string, ApiResponse>;
  security?: unknown[];
}

export interface ParameterObject {
  name: string;
  in: 'query' | 'path' | 'header' | 'cookie';
  required?: boolean;
  schema?: SchemaDefinition;
  description?: string;
}

export interface Endpoint {
  id: string;
  method: HttpMethod;
  path: string;
  summary: string;
  description: string;
  tags: string[];
  operationId?: string;
  parameters: ParameterObject[];
  requestBody?: OperationObject['requestBody'];
  responses: Record<string, ApiResponse>;
  requiresAuth: boolean;
  group: string;
}

// Order-sensitive: the first matching rule wins, so more specific prefixes (e.g. /v1/catalog/kb)
// must come before broader prefixes (/v1/catalog). Path shapes follow the backend's real routes.
// Group names are display labels translated at render (tCtx('apiGroup', name) in ApiDocPanel).
// Groups are displayed in the order they first appear here.
const CATEGORY_RULES: Array<{ test: RegExp; group: string }> = [
  { test: /^\/(login|register|logout)\b/,                    group: '认证与会话' },
  { test: /^\/mock-sso(\/|$)/,                               group: '认证与会话' },
  { test: /^\/v1\/auth(\/|$)/,                               group: '认证与会话' },
  { test: /^\/v1\/me(\/|$)/,                                 group: '用户与个人中心' },
  { test: /^\/v1\/users(\/|$)/,                              group: '用户与个人中心' },
  { test: /^\/v1\/chats(\/|$)/,                              group: '聊天对话' },
  { test: /^\/v1\/chat-runs(\/|$)/,                          group: '聊天运行' },
  { test: /^\/v1\/chat-shares(\/|$)/,                        group: '会话分享' },
  { test: /^\/v1\/agents(\/|$)/,                             group: '智能体' },
  { test: /^\/v1\/catalog\/kb(\/|$)/,                        group: '知识库' },
  { test: /^\/v1\/catalog(\/|$)/,                            group: '能力目录' },
  { test: /^\/v1\/memories(\/|$)/,                           group: '记忆系统' },
  { test: /^\/v1\/file(\/|$)/,                               group: '文件管理' },
  { test: /^\/files(\/|$)/,                                  group: '文件管理' },
  { test: /^\/v1\/content(\/|$)/,                            group: '内容管理' },
  { test: /^\/v1\/automations(\/|$)/,                        group: '自动化' },
  { test: /^\/v1\/code(\/|$)/,                               group: '代码执行' },
  { test: /^\/v1\/(artifacts|plans)(\/|$)/,                  group: '工件与计划' },
  { test: /^\/v1\/myspace(\/|$)/,                            group: '个人空间' },
  ...EDITION_API_CATEGORY_RULES,
  { test: /^\/v1\/projects(\/|$)/,                           group: '项目' },
  { test: /^\/v1\/(audit|summary|classify)(\/|$)/,           group: '辅助处理' },
  { test: /^\/v1\/(service-configs|models)(\/|$)/,           group: '系统配置' },
  { test: /^\/v1\/config(\/|$)/,                             group: '配置管理' },
  { test: /^\/v1\/admin(\/|$)/,                              group: '管理后台' },
  { test: /^\/(health|ready|live|metrics)\b/,                group: '运维监控' },
  { test: /^\/$/,                                            group: '运维监控' },
];

const OTHER_GROUP = '其他';
const GROUPS = [...new Set([...CATEGORY_RULES.map((rule) => rule.group), OTHER_GROUP])];

function detectAuth(op: OperationObject, path: string): boolean {
  if (op.security && op.security.length > 0) return true;
  // FastAPI's Depends-based auth mostly does not land in openapi.security, so fall back to path-prefix inference:
  // everything under /v1/ except the public sign-in endpoints requires a session or token.
  return path.startsWith('/v1/') && !/^\/v1\/auth\/(login|register|sso|callback|mock|providers)/.test(path);
}

export function normalizeOpenApi(spec: OpenApiSchema): Endpoint[] {
  const endpoints: Endpoint[] = [];
  for (const [path, methods] of Object.entries(spec.paths || {})) {
    for (const [methodRaw, op] of Object.entries(methods)) {
      const method = methodRaw.toUpperCase() as HttpMethod;
      if (!METHOD_OPTIONS.includes(method)) continue;
      endpoints.push({
        id: `${method} ${path}`,
        method,
        path,
        summary: op.summary || '',
        description: op.description || '',
        tags: op.tags || [],
        operationId: op.operationId,
        parameters: op.parameters || [],
        requestBody: op.requestBody,
        responses: op.responses || {},
        requiresAuth: detectAuth(op, path),
        group: CATEGORY_RULES.find((rule) => rule.test.test(path))?.group ?? OTHER_GROUP,
      });
    }
  }
  return endpoints.sort((a, b) => GROUPS.indexOf(a.group) - GROUPS.indexOf(b.group)
    || a.path.localeCompare(b.path) || a.method.localeCompare(b.method));
}

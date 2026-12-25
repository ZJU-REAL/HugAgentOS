import { useMemo, useState, type ReactNode } from 'react';
import { Button, Segmented, message } from 'antd';
import { Copy } from 'lucide-react';
import { t } from '../../i18n';
import { copyToClipboard } from '../../utils/clipboard';
import { IconButton } from '../ui';
import { ApiCode } from './ApiCode';
import { resolveRef, typeLabel, generateSample } from './apiDocSchemaHelpers';
import type { ApiComponents, Endpoint, JsonValue, ParameterObject, SchemaDefinition } from './apiDocModel';

function buildCurl(endpoint: Endpoint, sample: JsonValue): string {
  const lines = [`curl -X ${endpoint.method} '${window.location.origin}/api${endpoint.path}'`];
  if (endpoint.requiresAuth) lines.push("  -H 'Authorization: Bearer sk-jx-<YOUR_API_KEY>'");
  if (sample !== null && ['POST', 'PUT', 'PATCH'].includes(endpoint.method)) lines.push("  -H 'Content-Type: application/json'", `  -d '${JSON.stringify(sample, null, 2)}'`);
  return lines.join(' \\\n');
}

const asSchema = (params: ParameterObject[]): SchemaDefinition => ({ type: 'object', required: params.filter(param => param.required).map(param => param.name),
  properties: Object.fromEntries(params.map(param => [param.name, { ...param.schema, description: param.description || param.schema?.description }])) });

export function ApiDocDetail({ endpoint, components }: { endpoint: Endpoint; components: ApiComponents }) {
  const codes = Object.keys(endpoint.responses);
  const [code, setCode] = useState(codes[0] ?? '');
  const body = endpoint.requestBody?.content?.['application/json']?.schema;
  const response = endpoint.responses[code]?.content?.['application/json']?.schema;
  const sample = useMemo(() => body ? generateSample(body, components) : null, [body, components]);
  const result = useMemo(() => response ? generateSample(response, components) : null, [response, components]);
  const swagger = endpoint.operationId ? `/docs#/${endpoint.tags[0] || 'default'}/${endpoint.operationId}` : '/docs';
  const path = `${endpoint.method} ${endpoint.path}`;
  return <main>
    <section>
      <h1>{endpoint.summary || endpoint.path}</h1>
      <p className="jx-apiPath"><code>{path}</code><IconButton label={t('复制')} icon={<Copy />} onClick={() => void copyToClipboard(endpoint.path).then(ok => ok && message.success(t('已复制')))} />
        {endpoint.requiresAuth && <span>{t('需要 API-Key')}</span>}</p>
      {endpoint.description && endpoint.description !== endpoint.summary && <p className="jx-apiNote">{endpoint.description}</p>}
      {([['path', t('路径')], ['query', t('查询')], ['header', t('请求头')]] as const).map(([place, title]) => {
        const params = endpoint.parameters.filter(param => param.in === place);
        return params.length > 0 && <SchemaFields key={place} title={title} schema={asSchema(params)} components={components} />;
      })}
      {['POST', 'PUT', 'PATCH'].includes(endpoint.method) && (body ? <SchemaFields title={t('请求体')} schema={body} components={components} /> : <><h2>{t('请求体')}</h2><p>{t('无请求体')}</p></>)}
      {response && <SchemaFields title={t('返回')} schema={response} components={components} />}
    </section>
    <aside>
      <ApiCode title="cURL" tools={<Button size="small" onClick={() => window.open(swagger, '_blank')}>{t('在 Swagger 中调试')}</Button>}>{buildCurl(endpoint, sample)}</ApiCode>
      {codes.length > 0 && <ApiCode title={t('返回')} tools={codes.length > 1 && <Segmented size="small" value={code} onChange={setCode} options={codes} />}>
        {result === null ? endpoint.responses[code]?.description || t('无返回内容') : JSON.stringify(result, null, 2)}</ApiCode>}
    </aside>
  </main>;
}

const MAX_DEPTH = 5;

/** 引用、数组、联合类型展开成能列字段的对象；循环引用到此为止。 */
function objectSchemas(schema: SchemaDefinition | undefined, components: ApiComponents, seen: string[]): Array<{ schema: SchemaDefinition; seen: string[] }> {
  if (!schema) return [];
  if (schema.$ref) return seen.includes(schema.$ref) ? [] : objectSchemas(resolveRef(schema.$ref, components), components, [...seen, schema.$ref]);
  if (schema.items) return objectSchemas(schema.items, components, seen);
  const parts = [...(schema.allOf ?? []), ...(schema.anyOf ?? []), ...(schema.oneOf ?? [])];
  return [...(schema.properties ? [{ schema, seen }] : []), ...parts.flatMap(part => objectSchemas(part, components, seen))];
}

const about = (schema: SchemaDefinition) => [schema.description, schema.enum?.length && schema.enum.map(String).join(t('、')),
  schema.default !== undefined && schema.default !== null && t('默认 {value}', { value: JSON.stringify(schema.default) })].filter(Boolean).join(t('，'));

function Field({ name, schema, required, components, seen, depth }: {
  name: string; schema: SchemaDefinition; required: boolean; components: ApiComponents; seen: string[]; depth: number;
}) {
  const nested = depth < MAX_DEPTH ? objectSchemas(schema, components, seen) : [];
  const [open, setOpen] = useState(depth === 0 && nested.length === 1);
  return <>
    <div className="jx-apiField" style={{ paddingLeft: depth * 16 }}>
      <span><code>{name}</code><small>{typeLabel(schema)}</small>{required && <b>{t('必填')}</b>}
        {nested.length > 0 && <button type="button" className="jx-apiExpand" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? t('收起') : t('展开')}</button>}</span>
      <span>{about(schema)}</span>
    </div>
    {open && nested.map((part, index) => <Fields key={index} {...part} components={components} depth={depth + 1} />)}
  </>;
}

function Fields({ schema, seen, components, depth }: { schema: SchemaDefinition; seen: string[]; components: ApiComponents; depth: number }): ReactNode {
  return Object.entries(schema.properties ?? {}).map(([name, field]) => <Field key={name} name={name} schema={field} required={!!schema.required?.includes(name)} components={components} seen={seen} depth={depth} />);
}

/** 一组字段：名称、类型、是否必填和说明。 */
function SchemaFields({ title, schema, components }: { title: string; schema: SchemaDefinition; components: ApiComponents }) {
  const parts = objectSchemas(schema, components, []);
  return <div className="jx-apiFields"><h2>{title}</h2>
    {parts.length ? parts.map((part, index) => <Fields key={index} {...part} components={components} depth={0} />) : <p>{about(schema) || typeLabel(schema)}</p>}
  </div>;
}

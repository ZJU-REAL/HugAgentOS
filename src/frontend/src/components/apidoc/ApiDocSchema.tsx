import { useState, type ReactNode } from 'react';
import { t } from '../../i18n';
import type { ApiComponents, SchemaDefinition } from './apiDocModel';
import { resolveRef, typeLabel } from './apiDocSchemaHelpers';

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
export function SchemaFields({ title, schema, components }: { title: string; schema: SchemaDefinition; components: ApiComponents }) {
  const parts = objectSchemas(schema, components, []);
  return <div className="jx-apiFields"><h2>{title}</h2>
    {parts.length ? parts.map((part, index) => <Fields key={index} {...part} components={components} depth={0} />) : <p>{about(schema) || typeLabel(schema)}</p>}
  </div>;
}

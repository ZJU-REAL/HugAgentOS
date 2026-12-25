import type { ApiComponents, JsonValue, SchemaDefinition } from './apiDocModel';

export function resolveRef(ref: string, components: ApiComponents): SchemaDefinition | undefined {
  let cur: unknown = { components };
  for (const p of ref.replace(/^#\//, '').split('/')) {
    cur = cur && typeof cur === 'object' ? (cur as Record<string, unknown>)[p] : undefined;
  }
  return cur && typeof cur === 'object' ? cur as SchemaDefinition : undefined;
}

export function typeLabel(def?: SchemaDefinition): string {
  if (!def) return '?';
  if (def.$ref) return def.$ref.split('/').pop() || 'ref';
  if (def.type === 'array') {
    const inner = def.items?.type || (def.items?.$ref ? def.items.$ref.split('/').pop() : '?');
    return `array<${inner}>`;
  }
  const choices = def.anyOf ?? def.oneOf;
  if (choices) return choices.filter(choice => choice.type !== 'null').map(typeLabel).join(' | ');
  if (Array.isArray(def.allOf)) return 'allOf';
  return def.type || def.format || '?';
}

export function generateSample(schema: SchemaDefinition | undefined, components: ApiComponents, visited: ReadonlySet<string> = new Set()): JsonValue {
  if (!schema) return null;

  if (schema.$ref) {
    if (visited.has(schema.$ref)) return null;
    return generateSample(resolveRef(schema.$ref, components), components, new Set(visited).add(schema.$ref));
  }
  if (schema.example !== undefined) return schema.example;
  if (schema.default !== undefined) return schema.default;
  if (Array.isArray(schema.enum) && schema.enum.length > 0) return schema.enum[0];
  if (Array.isArray(schema.allOf)) {
    const merged: Record<string, JsonValue> = {};
    for (const s of schema.allOf) Object.assign(merged, generateSample(s, components, visited) || {});
    return merged;
  }
  if (Array.isArray(schema.anyOf) && schema.anyOf.length > 0) return generateSample(schema.anyOf[0], components, visited);
  if (Array.isArray(schema.oneOf) && schema.oneOf.length > 0) return generateSample(schema.oneOf[0], components, visited);
  if (schema.type === 'array') return [generateSample(schema.items, components, visited)];
  if (schema.type === 'object' || schema.properties) {
    const out: Record<string, JsonValue> = {};
    for (const [k, def] of Object.entries(schema.properties || {})) {
      out[k] = generateSample(def, components, visited);
    }
    return out;
  }
  switch (schema.type) {
    case 'string':
      if (schema.format === 'date-time') return '2025-01-01T00:00:00Z';
      if (schema.format === 'date') return '2025-01-01';
      if (schema.format === 'uuid') return '00000000-0000-0000-0000-000000000000';
      return 'string';
    case 'integer':
    case 'number': return 0;
    case 'boolean': return false;
    default: return null;
  }
}

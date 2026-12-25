/**
 * Field-mapping pointer evaluator: a whitelist parser, not an expression engine.
 * That is what makes a plugin manifest safe to treat as data rather than code.
 *
 *   $                    the current value
 *   $.field              a property
 *   $.a.b                nested properties
 *   $.items[]            an array
 *   $.items[].name       a property of each array element (column mapping)
 *   $root. / $node. / $item.   action scopes (see resolveParams)
 */

const SCOPE_PREFIXES = ['$root', '$node', '$item'] as const;
type PointerScope = typeof SCOPE_PREFIXES[number];

export function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/** Own properties only: through the prototype chain a declaration could name `constructor` and reach a host built-in. */
function ownProperty(source: Record<string, unknown>, key: string): unknown {
  return Object.prototype.hasOwnProperty.call(source, key) ? source[key] : undefined;
}

function parseMaybeJson(value: unknown): unknown {
  if (typeof value !== 'string') return value;
  const trimmed = value.trim();
  if (!trimmed || (trimmed[0] !== '{' && trimmed[0] !== '[')) return value;
  try {
    return JSON.parse(trimmed) as unknown;
  } catch {
    return value;
  }
}

/** Peel the wrapper keys a plugin declares off an MCP result (`{result: "...json..."}`, `{结果: {...}}`). */
export function unwrap(value: unknown, keys: string[] | undefined): unknown {
  let current = parseMaybeJson(value);
  for (let depth = 0; depth < 6; depth += 1) {
    if (!isRecord(current)) break;
    const record = current;
    const hit = keys?.find((key) => Object.prototype.hasOwnProperty.call(record, key));
    if (!hit) break;
    current = parseMaybeJson(record[hit]);
  }
  return current;
}

interface Step {
  key: string;
  spread: boolean;
}

function parseSteps(pointer: string): { scope: PointerScope | null; steps: Step[] } | null {
  const text = (pointer || '').trim();
  if (!text.startsWith('$')) return null;

  let scope: PointerScope | null = null;
  let rest = text.slice(1);
  for (const prefix of SCOPE_PREFIXES) {
    const name = prefix.slice(1);
    if (rest === name || rest.startsWith(`${name}.`)) {
      scope = prefix;
      rest = rest.slice(name.length);
      break;
    }
  }
  if (!rest) return { scope, steps: [] };
  if (!rest.startsWith('.')) return null;

  const steps: Step[] = [];
  for (const raw of rest.slice(1).split('.')) {
    if (!raw) return null;
    const spread = raw.endsWith('[]');
    const key = spread ? raw.slice(0, -2) : raw;
    if (!key || key.includes('[') || key.includes(']')) return null;
    steps.push({ key, spread });
  }
  return { scope, steps };
}

/** Resolve one pointer against a value. Returns undefined when it does not match. */
export function readPointer(value: unknown, pointer: string): unknown {
  const parsed = parseSteps(pointer);
  if (!parsed) return undefined;

  let current = value;
  for (const step of parsed.steps) {
    if (Array.isArray(current)) {
      // `$.items[].name` — map the remaining key across the array.
      current = current
        .map((item) => (isRecord(item) ? ownProperty(item, step.key) : undefined))
        .filter((item) => item !== undefined);
      continue;
    }
    if (!isRecord(current)) return undefined;
    current = ownProperty(current, step.key);
    if (step.spread) {
      current = Array.isArray(current) ? current : parseMaybeJson(current);
      if (!Array.isArray(current)) return undefined;
    }
  }
  return current;
}

/** The first spec that resolves to something; a spec that is not a pointer is a literal. */
function readFirst(value: unknown, specs: unknown): unknown {
  const list = Array.isArray(specs) ? specs : [specs];
  for (const spec of list) {
    const result = typeof spec === 'string' && spec.startsWith('$') ? readPointer(value, spec) : spec;
    if (result !== undefined && result !== null && result !== '') return result;
  }
  return undefined;
}

/** A pointer's value coerced to display text ('' when absent). */
export function readText(value: unknown, spec: unknown): string {
  const result = readFirst(value, spec);
  if (typeof result === 'string') return result;
  if (typeof result === 'number' || typeof result === 'boolean') return String(result);
  if (Array.isArray(result)) return result.filter((x) => x != null).map(String).join('、');
  return '';
}

/** A pointer's value coerced to a finite number (undefined when not numeric). */
export function readNumber(value: unknown, spec: unknown): number | undefined {
  const result = readFirst(value, spec);
  // Upstream figures often arrive decorated ("1,234", "23.5%", "12亿元").
  const number = typeof result === 'string' ? Number(result.replace(/[,\s]/g, '').match(/-?\d+(\.\d+)?/)?.[0] ?? NaN) : result;
  return typeof number === 'number' && Number.isFinite(number) ? number : undefined;
}

/** A pointer's value as an array of records (empty when it is not a list). */
export function readRecords(value: unknown, spec: unknown): Array<Record<string, unknown>> {
  return readArray(value, spec).filter(isRecord);
}

export function readArray(value: unknown, spec: unknown): unknown[] {
  const result = readFirst(value, spec);
  return Array.isArray(result) ? result : [];
}

/** A pointer's value as a record (empty when it is not an object). */
export function readRecord(value: unknown, spec: unknown): Record<string, unknown> {
  const result = spec === undefined ? value : readFirst(value, spec);
  return isRecord(result) ? result : {};
}

/**
 * Resolve an action's `params` at click time: `$node.x` reads the clicked graph
 * node, `$item.x` the clicked list row, `$root.x` and `$.x` the whole tool output.
 */
export function resolveParams(
  params: Record<string, string> | undefined,
  scopes: { root?: unknown; node?: unknown; item?: unknown },
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, spec] of Object.entries(params || {})) {
    if (typeof spec !== 'string') continue;
    if (!spec.startsWith('$')) {
      out[key] = spec;
      continue;
    }
    const parsed = parseSteps(spec);
    if (!parsed) continue;
    const target =
      parsed.scope === '$node' ? scopes.node
      : parsed.scope === '$item' ? scopes.item
      : scopes.root;
    const value = readPointer(target, spec);
    if (value !== undefined) out[key] = value;
  }
  return out;
}

export function clip(text: string, max = 90): string {
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

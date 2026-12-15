// Shared plumbing for the parity tests: baseline loading, file listing, text corpora.
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

export const parityDir = dirname(fileURLToPath(import.meta.url));
export const desktopDir = join(parityDir, '..', '..');

export function baseline<T>(name: string): T {
  return JSON.parse(readFileSync(join(parityDir, name), 'utf8')) as T;
}

export function filesUnder(dir: string, filter: (path: string) => boolean = () => true): string[] {
  if (!existsSync(dir)) return [];
  const out: string[] = [];
  for (const name of readdirSync(dir).sort()) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) out.push(...filesUnder(path, filter));
    else if (filter(path)) out.push(path);
  }
  return out;
}

/** Every string reachable from a module's exports; functions contribute their source text. */
export function flattenStrings(value: unknown, out: string[] = [], seen = new Set<unknown>()): string[] {
  if (typeof value === 'string') out.push(value);
  else if (typeof value === 'function') out.push(value.toString());
  else if (value && typeof value === 'object' && !seen.has(value)) {
    seen.add(value);
    for (const item of Object.values(value)) flattenStrings(item, out, seen);
  }
  return out;
}

/** Text a fragment must be found in. Holds both evaluated values and raw source (escapes as written). */
export class Corpus {
  readonly parts: string[] = [];
  add(text: string): this {
    this.parts.push(text);
    return this;
  }
  get empty(): boolean {
    return this.parts.every((p) => p.trim() === '');
  }
  covers(fragment: string): boolean {
    const variants = new Set([
      fragment,
      fragment.replace(/\\/g, '\\\\').replace(/\n/g, '\\n').replace(/\t/g, '\\t'),
      fragment.replace(/"/g, '\\"'),
      fragment.replace(/'/g, "\\'"),
      fragment.replace(/\n/g, '\\n').replace(/"/g, '\\"'),
    ]);
    return this.parts.some((part) => [...variants].some((v) => part.includes(v)));
  }
}

export interface BaselineString {
  text: string;
  fragments: string[];
  lang: 'zh' | 'en';
  target: 'strings' | 'shared' | 'installer' | 'plist';
  kind: string;
  /** For `target: 'strings'`: the src/main/strings/<area>.ts file that must carry it. */
  area?: string;
}

export const PLATFORMS = ['macos', 'windows', 'linux'] as const;
export type PlatformName = (typeof PLATFORMS)[number];

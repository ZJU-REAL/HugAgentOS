// Globals for scripts/test-side-chat.tsx. Imported first so they exist before any app module evaluates
// (static imports instead of top-level `await import()`, which deadlocks on the chatStore cycle).
import { webcrypto } from 'node:crypto';
import { message } from 'antd';

const memory = new Map<string, string>();
const storage = { getItem: (key: string) => memory.get(key) ?? null, setItem: (key: string, value: string) => { memory.set(key, value); }, removeItem: (key: string) => { memory.delete(key); } };
if (!globalThis.crypto) Object.defineProperty(globalThis, 'crypto', { value: webcrypto });
Object.assign(globalThis, { localStorage: storage, window: { location: { pathname: '/', origin: 'http://localhost', href: 'http://localhost/' }, localStorage: storage, sessionStorage: storage, setTimeout, clearTimeout, addEventListener() {}, removeEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }), innerWidth: 1440 } });
Object.assign(globalThis, { document: { documentElement: {}, addEventListener() {}, removeEventListener() {}, visibilityState: 'visible' } });

export const warnings: string[] = [];
export const errors: string[] = [];
for (const name of ['info', 'success'] as const) message[name] = (() => () => {}) as typeof message[typeof name];
message.warning = ((text: string) => { warnings.push(String(text)); }) as unknown as typeof message.warning;
message.error = ((text: string) => { errors.push(String(text)); }) as unknown as typeof message.error;

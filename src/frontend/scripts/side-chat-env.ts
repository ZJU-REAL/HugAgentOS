// Globals for scripts/test-side-chat.tsx (imported first before app modules evaluate).
import { message } from 'antd';
import { installDomGlobals } from './lib/ts-test-helpers';

installDomGlobals();
export const warnings: string[] = [];
export const errors: string[] = [];
for (const name of ['info', 'success'] as const) message[name] = (() => () => {}) as typeof message[typeof name];
message.warning = ((text: string) => { warnings.push(String(text)); }) as unknown as typeof message.warning;
message.error = ((text: string) => { errors.push(String(text)); }) as unknown as typeof message.error;

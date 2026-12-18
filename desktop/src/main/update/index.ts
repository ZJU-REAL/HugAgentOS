// Auto update. Pure Node except install/.
import type { CreateUpdateService } from '../contracts/index.ts';
import { createService } from './service.ts';

export const createUpdateService: CreateUpdateService = (deps) => createService(deps);

/** Update status, the `update` field of the desktop status frames. */
export { status as updateStatus, subscribe as subscribeUpdateStatus } from './state.ts';

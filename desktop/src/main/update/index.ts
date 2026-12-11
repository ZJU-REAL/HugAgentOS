// Auto update. Pure Node except install/.
import type { CreateUpdateService } from '../contracts/index.ts';
import { createService } from './service.ts';

export const createUpdateService: CreateUpdateService = (deps) => createService(deps);

/** Update status for /__desktop/update/status and the setup status `update` field. */
export { status as updateStatus, subscribe as subscribeUpdateStatus } from './state.ts';

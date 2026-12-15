// Entry: single-instance lock → app/bootstrap.
import { start } from './app/start.ts';
import { realModules } from './app/modules.ts';

start({ modules: realModules });

import { resolve } from 'node:path';
import { workbenchTestPython } from './workbench-test-python.mjs';
import { runWorkbenchPluginSuite } from './lib/workbench-http-harness.mjs';

await runWorkbenchPluginSuite({
  python: workbenchTestPython(resolve('../..')),
  scratchName: 'workbench-07',
  host: 'wb07.test',
  port: 5217,
});

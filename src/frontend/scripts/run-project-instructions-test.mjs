import { build } from 'esbuild';
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';

const values = new Map();
const browserStorage = {getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key)};
globalThis.localStorage = browserStorage;
globalThis.document = {documentElement: {}, addEventListener() {}, removeEventListener() {}};
globalThis.window = {location: {pathname: '/', origin: 'http://localhost'}, localStorage: browserStorage, sessionStorage: browserStorage, addEventListener() {}, removeEventListener() {}, setTimeout, clearTimeout};

// Exercise the real Zustand store; replace only its browser/API boundaries.
globalThis.projectTestApi = {};
const apiNames = ['createProject', 'deleteProject', 'listProjects',
  'removeProjectFile', 'toggleProjectFavorite', 'updateProject', 'uploadProjectFile'];
const outdir = resolve('node_modules/.tmp/project-instructions');
await build({
  entryPoints: ['scripts/test-project-instructions.ts'], bundle: true, platform: 'node',
  format: 'esm', outdir, splitting: true, outExtension: { '.js': '.mjs' }, loader: { '.css': 'empty', '.woff': 'empty', '.woff2': 'empty', '.ttf': 'empty' }, define: { 'import.meta.env': '{}' },
  plugins: [{
    name: 'project-browser-boundaries',
    setup(build) {
      build.onResolve({ filter: /^\.\.\/api$|^\.\.\/editionApi$|^\.\.\/storage$|^\.\/chatStore$|^\.\.\/i18n$|^\.\.\/routing\/navigation$/ }, (args) => {
        if (args.importer.endsWith('/stores/projectStore.ts')) return { path: args.path, namespace: 'test-boundary' };
      });
      build.onLoad({ filter: /.*/, namespace: 'test-boundary' }, (args) => ({
        contents: args.path === '../api'
          ? `export const getProject=(...a)=>globalThis.projectTestApi.read(...a);
             export const updateProjectInstructions=(...a)=>globalThis.projectTestApi.write(...a);
             export const listProjectChats=(...a)=>globalThis.projectTestApi.chats(...a);
             export const listProjectFiles=(...a)=>globalThis.projectTestApi.files(...a);
             ${apiNames.map(n => `export const ${n}=()=>{throw new Error('Unexpected API call: ${n}');};`).join('\n')}`
          : args.path === '../routing/navigation' ? 'export const navigateTo=()=>{}; export const pathForPanel=()=>"/projects/p1"; export const setProjectOpener=()=>{};'
          : args.path === '../editionApi' ? 'export const listMyTeamsForProjects=async()=>[];'
          : args.path === '../storage' ? 'export const registerUnboundProject=()=>{};'
          : args.path === './chatStore' ? `export { useChatStore, isAddressableChat, isLocalDraftChat, withoutChatUrlSync } from ${JSON.stringify(resolve('src/stores/chatStore.ts'))};`
          : 'export const t=(value)=>value;',
        loader: 'js', resolveDir: process.cwd(),
      }));
    },
  }],
});
await import(pathToFileURL(resolve(outdir, 'test-project-instructions.mjs')).href);

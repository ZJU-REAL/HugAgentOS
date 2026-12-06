import { readFile } from 'node:fs/promises';

/**
 * Lets an esbuild fixture import full pages. The app's i18n module awaits its English dictionary at
 * the top level, which deadlocks on the store import cycles in an esbuild bundle; fixtures run in
 * Chinese and never load it. Assets imported with `?url` resolve to a placeholder.
 */
export const browserFixturePlugin = { name: 'browser-fixture', setup(build) {
  build.onLoad({ filter: /[/\\]src[/\\]i18n[/\\]index\.ts$/ }, async ({ path }) => ({
    contents: (await readFile(path, 'utf8')).replace(/\(await import\('\.\/en'\)\)\.EN_DICT/, '{}'), loader: 'ts',
  }));
  build.onResolve({ filter: /[?]url$/ }, args => ({ path: args.path, namespace: 'asset-url' }));
  build.onLoad({ filter: /.*/, namespace: 'asset-url' }, () => ({ contents: 'export default "/asset"', loader: 'js' }));
} };

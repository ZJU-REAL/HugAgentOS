import assert from 'node:assert/strict';
import { clientDownloadTarget, latestClientDownloadUrl } from '../src/desktop/clientDownload';

globalThis.window = { location: { href: 'https://hugagent.quant-chi.com/' } } as unknown as Window & typeof globalThis;

const targets: [string, string, string | null, number?][] = [
  ['Mozilla/5.0 (Windows NT 10.0; Win64; x64)', 'Win32', 'windows-x86_64'],
  ['Mozilla/5.0 (Macintosh; arm64 Mac OS X)', 'MacIntel', 'darwin-aarch64'],
  ['Mozilla/5.0 (X11; Linux aarch64)', 'Linux aarch64', 'linux-aarch64'],
  ['Mozilla/5.0 (Linux; Android 14)', 'Linux armv8l', null],
  ['Mozilla/5.0 (Macintosh; Intel Mac OS X)', 'MacIntel', null, 5],
];
for (const [agent, platform, expected, touch] of targets) assert.equal(clientDownloadTarget(agent, platform, touch), expected);

const target = 'windows-x86_64';
const expected = 'https://hugagent.quant-chi.com/api/v1/desktop/download/client.exe';
const success = async (input: RequestInfo | URL) => {
  assert.equal(String(input), 'https://hugagent.quant-chi.com/api/v1/desktop/latest.json?target=windows&arch=x86_64');
  return Response.json({ platforms: { [target]: { url: expected } } });
};
assert.equal(await latestClientDownloadUrl(target, '/api', success as typeof fetch), expected);
assert.equal(await latestClientDownloadUrl(target, '/api', (async () => new Response(null, { status: 204 })) as typeof fetch), null);
await assert.rejects(
  latestClientDownloadUrl(target, '/api', (async () => Response.json({
    platforms: { [target]: { url: 'https://other.example/client.exe' } },
  })) as typeof fetch),
  /Invalid desktop download URL/,
);
console.log('client download checks passed');

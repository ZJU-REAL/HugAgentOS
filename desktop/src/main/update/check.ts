// Update check: the manifest request (30 s budget) and the private, verified copy of the package
// that is handed to the platform installer.
import { copyFile, mkdtemp, rm, stat } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { PayloadTarget } from '../contracts/index.ts';
import { updateStrings as t } from '../strings/update.ts';
import { errorText } from '../util/errors.ts';
import { parseManifest, updateEndpoint, type BundleKind, type UpdateOffer } from './manifest.ts';
import { MAX_BYTES, verifyFile } from './minisign.ts';
import type { FetchFn } from './staging.ts';

const MANIFEST_TIMEOUT_MS = 30_000;

export interface FindUpdateOptions {
  updateBase: string;
  target: PayloadTarget;
  currentVersion: string;
  kind: BundleKind;
  fetch?: FetchFn;
}

/** Ok(null) for 204 or no newer version; errors carry the user-visible prefixes from strings/update.ts. */
export async function findUpdate(options: FindUpdateOptions): Promise<UpdateOffer | null> {
  let url: URL;
  try {
    url = updateEndpoint(options.updateBase, options.target);
  } catch (error) {
    throw new Error(t.invalidEndpoint(errorText(error)));
  }
  try {
    const response = await (options.fetch ?? fetch)(url, {
      headers: { accept: 'application/json', 'user-agent': 'hugagent-desktop-updater' },
      signal: AbortSignal.timeout(MANIFEST_TIMEOUT_MS),
    });
    if (response.status === 204) return null;
    if (!response.ok) {
      await response.body?.cancel();
      throw new Error('Could not fetch a valid release JSON from the remote');
    }
    return parseManifest(await response.json(), options.target, options.currentVersion, options.kind);
  } catch (error) {
    throw new Error(t.checkFailed(errorText(error)));
  }
}

const EXTENSIONS: Record<BundleKind, string> = {
  nsis: '-installer.exe', app: '.app.tar.gz', appimage: '.AppImage', deb: '.deb',
};

/**
 * Copies the staged package into a private `<app>-<version>-updater-*` temp directory (swept by
 * cleanup.ts) and verifies that copy, so the checked bytes cannot change before installation.
 * A package that fails the size or signature check is removed from the staging directory.
 */
export async function privateVerifiedCopy(
  staged: string, offer: UpdateOffer, publicKey: string, appName: string, kind: BundleKind,
  tempDir: string = tmpdir(),
): Promise<string> {
  const reject = async (reason: string) => {
    await rm(staged, { force: true });
    throw new Error(reason);
  };
  if ((await stat(staged)).size > MAX_BYTES) await reject(t.tooLarge);
  const dir = await mkdtemp(join(tempDir, `${appName}-${offer.version}-updater-`));
  const copy = join(dir, `${appName}-${offer.version}${EXTENSIONS[kind]}`);
  try {
    await copyFile(staged, copy);
  } catch (error) {
    await rm(dir, { recursive: true, force: true });
    throw error;
  }
  try {
    await verifyFile(copy, offer.signature, publicKey);
  } catch (error) {
    await rm(dir, { recursive: true, force: true });
    return reject(t.signatureFailed(errorText(error)));
  }
  return copy;
}

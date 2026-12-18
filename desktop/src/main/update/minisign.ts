// minisign verification with node:crypto Ed25519: prehashed `ED` signatures (what
// scripts/minisign.mjs writes), the trusted comment always checked. Keys and signatures are base64 of the minisign text files
// (the brand's updater public key, config/brand.ts; `<artifact>.sig` next to each package).
import { createPublicKey, verify, type KeyObject } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { stat } from 'node:fs/promises';
import { blake2b } from '@noble/hashes/blake2.js';

/** No update package is larger than 8 GiB. */
export const MAX_BYTES = 8 * 1024 * 1024 * 1024;

const SPKI_ED25519 = Buffer.from('302a300506032b6570032100', 'hex');

export interface MinisignPublicKey {
  keyId: Buffer;
  key: KeyObject;
}

export interface MinisignSignature {
  keyId: Buffer;
  signature: Buffer;
  trustedComment: string;
  globalSignature: Buffer;
}

function decodeText(value: string, what: string): string {
  const trimmed = value.trim();
  if (!/^[A-Za-z0-9+/=\s]+$/.test(trimmed)) throw new Error(`invalid ${what} encoding`);
  return Buffer.from(trimmed, 'base64').toString('utf8');
}

function lines(textValue: string): string[] {
  return textValue.split('\n').map((line) => line.replace(/\r$/, ''));
}

function base64Bytes(value: string | undefined, length: number, what: string): Buffer {
  const bytes = Buffer.from((value ?? '').trim(), 'base64');
  if (bytes.length !== length) throw new Error(`invalid ${what}`);
  return bytes;
}

export function parsePublicKey(encoded: string): MinisignPublicKey {
  const textLines = lines(decodeText(encoded, 'public key'));
  if (!textLines[0]?.startsWith('untrusted comment:')) throw new Error('invalid public key');
  const raw = base64Bytes(textLines[1], 42, 'public key');
  if (raw.subarray(0, 2).toString('latin1') !== 'Ed') throw new Error('unsupported public key algorithm');
  const key = createPublicKey({ key: Buffer.concat([SPKI_ED25519, raw.subarray(10)]), format: 'der', type: 'spki' });
  return { keyId: raw.subarray(2, 10), key };
}

export function parseSignature(encoded: string): MinisignSignature {
  const textLines = lines(decodeText(encoded, 'signature'));
  if (!textLines[0]?.startsWith('untrusted comment:')) throw new Error('invalid signature');
  const raw = base64Bytes(textLines[1], 74, 'signature');
  if (raw.subarray(0, 2).toString('latin1') !== 'ED') throw new Error('unsupported signature algorithm');
  const trusted = textLines[2];
  if (!trusted?.startsWith('trusted comment: ')) throw new Error('missing trusted comment');
  return {
    keyId: raw.subarray(2, 10),
    signature: raw.subarray(10),
    trustedComment: trusted.slice('trusted comment: '.length),
    globalSignature: base64Bytes(textLines[3], 64, 'global signature'),
  };
}

function checkHeader(sig: MinisignSignature, pk: MinisignPublicKey): void {
  if (!sig.keyId.equals(pk.keyId)) throw new Error('signature key id does not match the public key');
  const global = Buffer.concat([sig.signature, Buffer.from(sig.trustedComment, 'utf8')]);
  if (!verify(null, global, pk.key, sig.globalSignature)) throw new Error('invalid trusted comment signature');
}

/** The prehash a package is signed over: BLAKE2b-512, fed chunk by chunk. */
export function packageHash(): { update(chunk: Uint8Array): void; digest(): Uint8Array } {
  // Not createHash('blake2b512'): Electron's BoringSSL has no BLAKE2b.
  const hash = blake2b.create({ dkLen: 64 });
  return {
    update: (chunk) => void hash.update(chunk),
    digest: () => hash.digest(),
  };
}

/** Throws with the reason when `publicKey` did not sign the package whose packageHash() is `digest`. */
export function verifyDigest(digest: Uint8Array, signature: string, publicKey: string): void {
  const pk = parsePublicKey(publicKey);
  const sig = parseSignature(signature);
  checkHeader(sig, pk);
  if (!verify(null, digest, pk.key, sig.signature)) throw new Error('signature verification failed');
}

/** Streams the file; throws with the reason when `publicKey` did not sign it. */
export async function verifyFile(path: string, signature: string, publicKey: string): Promise<void> {
  // Key and header first: a wrong key fails before the package is read.
  checkHeader(parseSignature(signature), parsePublicKey(publicKey));
  const size = (await stat(path)).size;
  if (size > MAX_BYTES) throw new Error('package exceeds 8 GiB');
  const hash = packageHash();
  for await (const chunk of createReadStream(path)) hash.update(chunk as Buffer);
  verifyDigest(hash.digest(), signature, publicKey);
}

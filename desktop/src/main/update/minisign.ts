// minisign verification with node:crypto Ed25519: legacy `Ed` and prehashed `ED` signatures, the
// trusted comment always checked. Keys and signatures are base64 of the minisign text files
// (the built-in public key below, `<artifact>.sig` next to each package).
import { createHash, createPublicKey, verify, type KeyObject } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { stat } from 'node:fs/promises';

/** No update package is larger than 8 GiB. */
export const MAX_BYTES = 8 * 1024 * 1024 * 1024;
/** Legacy (non-prehashed) signatures need the whole package in memory. */
const MAX_LEGACY_BYTES = 1024 * 1024 * 1024;

/** Updater public key trusted by every installed client (key id 28228CD179B81766). */
export const UPDATER_PUBLIC_KEY =
  'dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDI4MjI4Q0QxNzlCODE3NjYKUldSbUY3aDUwWXdpS0w2bW1tYzU4Tk4xUDJpRnRLdUhZVjc4ZXIyYzhoWUtHUjMzUkhnRS9RRkoK';

const SPKI_ED25519 = Buffer.from('302a300506032b6570032100', 'hex');

export interface MinisignPublicKey {
  keyId: Buffer;
  key: KeyObject;
}

export interface MinisignSignature {
  prehashed: boolean;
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
  const algorithm = raw.subarray(0, 2).toString('latin1');
  if (algorithm !== 'Ed' && algorithm !== 'ED') throw new Error('unsupported signature algorithm');
  const trusted = textLines[2];
  if (!trusted?.startsWith('trusted comment: ')) throw new Error('missing trusted comment');
  return {
    prehashed: algorithm === 'ED',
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

function checkMessage(message: Buffer, sig: MinisignSignature, pk: MinisignPublicKey): void {
  if (!verify(null, message, pk.key, sig.signature)) throw new Error('signature verification failed');
}

/** Throws with the reason when `data` is not signed by `publicKey`. */
export function verifyBytes(data: Buffer, signature: string, publicKey: string): void {
  const pk = parsePublicKey(publicKey);
  const sig = parseSignature(signature);
  checkHeader(sig, pk);
  checkMessage(sig.prehashed ? createHash('blake2b512').update(data).digest() : data, sig, pk);
}

/** Streams the file for prehashed signatures; bounded by the 8 GiB package limit. */
export async function verifyFile(path: string, signature: string, publicKey: string): Promise<void> {
  const pk = parsePublicKey(publicKey);
  const sig = parseSignature(signature);
  checkHeader(sig, pk);
  const size = (await stat(path)).size;
  if (size > MAX_BYTES) throw new Error('package exceeds 8 GiB');
  if (!sig.prehashed) {
    if (size > MAX_LEGACY_BYTES) throw new Error('legacy signature over a package larger than 1 GiB');
    const chunks: Buffer[] = [];
    for await (const chunk of createReadStream(path)) chunks.push(chunk as Buffer);
    return checkMessage(Buffer.concat(chunks), sig, pk);
  }
  const hash = createHash('blake2b512');
  for await (const chunk of createReadStream(path)) hash.update(chunk as Buffer);
  checkMessage(hash.digest(), sig, pk);
}

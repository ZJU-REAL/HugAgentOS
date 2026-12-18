// Build-time minisign signer: produces the `<artifact>.sig` files the updater verifies (base64 of the
// minisign signature file, prehashed `ED` algorithm). Reads HUGAGENT_UPDATER_PRIVATE_KEY (base64 of an
// rsign/minisign secret key file; or HUGAGENT_UPDATER_PRIVATE_KEY_PATH, a path to one) and
// HUGAGENT_UPDATER_PRIVATE_KEY_PASSWORD. The key is the one installed clients already trust.
import {
  createHash, createPrivateKey, createPublicKey, generateKeyPairSync, randomBytes, scryptSync, sign,
} from "node:crypto";
import { createReadStream, existsSync, readFileSync, writeFileSync } from "node:fs";
import { basename } from "node:path";

const PKCS8_ED25519 = Buffer.from("302e020100300506032b657004220420", "hex");
const DEFAULT_OPSLIMIT = 1048576n;
const DEFAULT_MEMLIMIT = 33554432n;

/** libsodium crypto_pwhash_scryptsalsa208sha256 pickparams(). */
export function scryptParams(opslimit, memlimit) {
  let ops = Number(opslimit < 32768n ? 32768n : opslimit);
  const mem = Number(memlimit);
  const r = 8;
  let logN = 1;
  let p;
  if (ops < mem / 32) {
    p = 1;
    const maxN = ops / (r * 4);
    for (logN = 1; logN < 63; logN += 1) if (2 ** logN > maxN / 2) break;
  } else {
    const maxN = mem / (r * 128);
    for (logN = 1; logN < 63; logN += 1) if (2 ** logN > maxN / 2) break;
    const maxrp = Math.min(Math.floor(ops / 4 / 2 ** logN), 0x3fffffff);
    p = Math.max(1, Math.floor(maxrp / r));
  }
  return { N: 2 ** logN, r, p };
}

function keystream(password, salt, opslimit, memlimit) {
  const { N, r, p } = scryptParams(opslimit, memlimit);
  return scryptSync(Buffer.from(password, "utf8"), salt, 104, { N, r, p, maxmem: 256 * N * r + 1024 * 1024 });
}

function decodeKeyFile(value) {
  const raw = existsSync(value) ? readFileSync(value, "utf8") : value;
  const textValue = /untrusted comment:/.test(raw) ? raw : Buffer.from(raw.trim(), "base64").toString("utf8");
  const line = textValue.split(/\r?\n/)[1];
  if (!line) throw new Error("The updater signing key is not a minisign secret key.");
  return Buffer.from(line.trim(), "base64");
}

/** → { keyId, seed, publicKey } ; checks the password by re-deriving the public key. */
export function parseSecretKey(value, password = "") {
  const bytes = decodeKeyFile(value);
  if (bytes.length !== 158 || bytes.subarray(0, 2).toString("latin1") !== "Ed") {
    throw new Error("The updater signing key is not an Ed25519 minisign secret key.");
  }
  const kdf = bytes.subarray(2, 4).toString("latin1");
  const salt = bytes.subarray(6, 38);
  const opslimit = bytes.readBigUInt64LE(38);
  const memlimit = bytes.readBigUInt64LE(46);
  const keynum = Buffer.from(bytes.subarray(54));
  if (kdf === "Sc") {
    const stream = keystream(password, salt, opslimit, memlimit);
    for (let i = 0; i < keynum.length; i += 1) keynum[i] ^= stream[i];
  } else if (kdf !== "\0\0") {
    throw new Error("Unsupported minisign key derivation.");
  }
  const keyId = keynum.subarray(0, 8);
  const seed = keynum.subarray(8, 40);
  const publicKey = keynum.subarray(40, 72);
  const derived = createPublicKey(privateKey(seed)).export({ format: "der", type: "spki" }).subarray(-32);
  if (!derived.equals(publicKey)) {
    throw new Error("Cannot decrypt the updater signing key: wrong HUGAGENT_UPDATER_PRIVATE_KEY_PASSWORD?");
  }
  return { keyId, seed, publicKey };
}

/** The Ed25519 private key for a raw 32-byte seed. */
export function privateKey(seed) {
  return createPrivateKey({ key: Buffer.concat([PKCS8_ED25519, seed]), format: "der", type: "pkcs8" });
}

async function blake2b(path) {
  const hash = createHash("blake2b512");
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest();
}

/** Minisign key id as printed in key files: the 8 id bytes reversed, upper-case hex. */
const keyIdHex = (bytes) => Buffer.from(bytes).reverse().toString("hex").toUpperCase();

/** Signs `path`; returns the base64 `.sig` content (minisign signature file, base64-encoded). */
export async function signFile(path, key, { timestamp = Math.floor(Date.now() / 1000) } = {}) {
  const sk = privateKey(key.seed);
  const signature = sign(null, await blake2b(path), sk);
  const trusted = `timestamp:${timestamp}\tfile:${basename(path)}`;
  const global = sign(null, Buffer.concat([signature, Buffer.from(trusted, "utf8")]), sk);
  const line = Buffer.concat([Buffer.from("ED", "latin1"), key.keyId, signature]).toString("base64");
  const body = `untrusted comment: signature from hugagent secret key\n${line}\ntrusted comment: ${trusted}\n${global.toString("base64")}\n`;
  return Buffer.from(body, "utf8").toString("base64");
}

/** The secret key from HUGAGENT_UPDATER_PRIVATE_KEY(_PATH), or null when the build is unsigned. */
export function signingKeyFromEnv(env = process.env) {
  const secret = env.HUGAGENT_UPDATER_PRIVATE_KEY?.trim() || env.HUGAGENT_UPDATER_PRIVATE_KEY_PATH?.trim();
  return secret ? parseSecretKey(secret, env.HUGAGENT_UPDATER_PRIVATE_KEY_PASSWORD ?? "") : null;
}

/**
 * Throws unless `key` is the secret half of `publicKey` (base64 of a minisign public key file):
 * packages signed with another key would be refused by every client built with that public key.
 */
export function assertSecretMatchesPublicKey(key, publicKey) {
  const text = Buffer.from(publicKey.trim(), "base64").toString("utf8");
  const raw = Buffer.from((text.split(/\r?\n/)[1] ?? "").trim(), "base64");
  if (raw.length !== 42 || raw.subarray(0, 2).toString("latin1") !== "Ed") {
    throw new Error("The brand updater public key (JX_UPDATER_PUBLIC_KEY) is not a minisign Ed25519 public key.");
  }
  if (!raw.subarray(2, 10).equals(key.keyId) || !raw.subarray(10).equals(key.publicKey)) {
    throw new Error(`The updater signing key (id ${keyIdHex(key.keyId)}) is not the brand updater public key ` +
      `(JX_UPDATER_PUBLIC_KEY, id ${keyIdHex(raw.subarray(2, 10))}): clients would refuse every update.`);
  }
}

/** Signs `path` with `key` and writes `<path>.sig`. */
export async function writeSignature(path, key) {
  writeFileSync(`${path}.sig`, await signFile(path, key), "utf8");
  return `${path}.sig`;
}

/** Test/dev helper: a fresh key pair as base64 key files (secret optionally encrypted). */
export function generateKeyPair(password = "", { opslimit = DEFAULT_OPSLIMIT, memlimit = DEFAULT_MEMLIMIT } = {}) {
  const { privateKey: sk, publicKey: pk } = generateKeyPairSync("ed25519");
  const seed = sk.export({ format: "der", type: "pkcs8" }).subarray(-32);
  const raw = pk.export({ format: "der", type: "spki" }).subarray(-32);
  const keyId = randomBytes(8);
  const salt = randomBytes(32);
  const keynum = Buffer.concat([keyId, seed, raw, Buffer.alloc(32)]);
  const encrypted = password !== "";
  if (encrypted) {
    const stream = keystream(password, salt, opslimit, memlimit);
    for (let i = 0; i < keynum.length; i += 1) keynum[i] ^= stream[i];
  }
  const limits = Buffer.alloc(16);
  limits.writeBigUInt64LE(opslimit, 0);
  limits.writeBigUInt64LE(memlimit, 8);
  const secretBytes = Buffer.concat([Buffer.from(encrypted ? "EdScB2" : "Ed\0\0B2", "latin1"), salt, limits, keynum]);
  const secret = `untrusted comment: rsign encrypted secret key\n${secretBytes.toString("base64")}\n`;
  const id = keyIdHex(keyId);
  const publicBytes = Buffer.concat([Buffer.from("Ed", "latin1"), keyId, raw]);
  const publicText = `untrusted comment: minisign public key: ${id}\n${publicBytes.toString("base64")}\n`;
  return {
    secret: Buffer.from(secret).toString("base64"),
    publicKey: Buffer.from(publicText).toString("base64"),
  };
}

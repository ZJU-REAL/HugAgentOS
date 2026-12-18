export interface SecretKey { keyId: Buffer; seed: Buffer; publicKey: Buffer }
export function scryptParams(opslimit: bigint, memlimit: bigint): { N: number; r: number; p: number };
export function parseSecretKey(value: string, password?: string): SecretKey;
export function signFile(path: string, key: SecretKey, options?: { timestamp?: number }): Promise<string>;
export function writeSignature(path: string, key: SecretKey): Promise<string>;
export function generateKeyPair(password?: string, limits?: { opslimit?: bigint; memlimit?: bigint }): { secret: string; publicKey: string };
export function signingKeyFromEnv(env?: Record<string, string | undefined>): SecretKey | null;
export function assertSecretMatchesPublicKey(key: SecretKey, publicKey: string): void;

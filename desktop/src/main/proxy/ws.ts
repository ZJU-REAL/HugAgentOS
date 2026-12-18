// Minimal RFC 6455 helpers: handshake, server frames, and a streaming frame meter that enforces
// the size limits (frame 16 MiB; message per caller) without buffering payloads.
import { createHash } from 'node:crypto';
import type { Duplex } from 'node:stream';

const GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';

export const OP_TEXT = 0x1;
export const OP_CLOSE = 0x8;
export const OP_PING = 0x9;
export const OP_PONG = 0xa;

export const MAX_FRAME_SIZE = 16 * 1024 * 1024;

export function acceptKey(key: string): string {
  return createHash('sha1').update(key + GUID).digest('base64');
}

/** Plain HTTP response on a raw upgrade socket, as rejected upgrades were answered in 1.0.x. */
export function rejectUpgrade(socket: Duplex, status: number, reason: string, body = ''): void {
  const payload = Buffer.from(body);
  const head = [
    `HTTP/1.1 ${status} ${reason}`,
    'connection: close',
    `content-length: ${payload.length}`,
    ...(payload.length ? ['content-type: text/plain; charset=utf-8'] : []),
  ];
  socket.end(Buffer.concat([Buffer.from(`${head.join('\r\n')}\r\n\r\n`), payload]));
}

export function acceptUpgrade(socket: Duplex, key: string): void {
  socket.write(
    'HTTP/1.1 101 Switching Protocols\r\nupgrade: websocket\r\nconnection: upgrade\r\n' +
      `sec-websocket-accept: ${acceptKey(key)}\r\n\r\n`,
  );
}

/** An unmasked server frame with FIN set. */
export function encodeFrame(opcode: number, payload: Buffer = Buffer.alloc(0)): Buffer {
  const length = payload.length;
  let header: Buffer;
  if (length < 126) {
    header = Buffer.from([0x80 | opcode, length]);
  } else if (length < 0x10000) {
    header = Buffer.alloc(4);
    header[0] = 0x80 | opcode;
    header[1] = 126;
    header.writeUInt16BE(length, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x80 | opcode;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(length), 2);
  }
  return Buffer.concat([header, payload]);
}

export interface FrameHeader {
  fin: boolean;
  opcode: number;
  length: number;
}

/**
 * Observes a WebSocket byte stream frame by frame. `push` returns false once a frame exceeds
 * MAX_FRAME_SIZE or a (possibly fragmented) data message exceeds `maxMessage`.
 */
export class FrameMeter {
  #maxMessage: number;
  #onFrame: (frame: FrameHeader, payload: Buffer | null) => void;
  #collectControl: boolean;
  #header = Buffer.alloc(0);
  #remaining = 0;
  #current: FrameHeader | null = null;
  #mask: Buffer | null = null;
  #control: Buffer[] = [];
  #message = 0;
  #failed = false;

  constructor(maxMessage: number, onFrame: (frame: FrameHeader, payload: Buffer | null) => void = () => {}, collectControl = false) {
    this.#maxMessage = maxMessage;
    this.#onFrame = onFrame;
    this.#collectControl = collectControl;
  }

  push(chunk: Buffer): boolean {
    if (this.#failed) return false;
    let offset = 0;
    while (offset < chunk.length) {
      if (this.#current) {
        const take = Math.min(this.#remaining, chunk.length - offset);
        if (this.#collectControl && this.#current.opcode >= 0x8) this.#control.push(chunk.subarray(offset, offset + take));
        offset += take;
        this.#remaining -= take;
        if (this.#remaining === 0) this.#complete();
        continue;
      }
      // A header is at most 14 bytes; an unfinished one stays buffered across chunks.
      const buffered = this.#header.length;
      const take = Math.min(14 - buffered, chunk.length - offset);
      this.#header = Buffer.concat([this.#header, chunk.subarray(offset, offset + take)]);
      const parsed = this.#parseHeader();
      if (parsed === null) {
        offset += take;
        continue;
      }
      if (parsed === false) return this.#fail();
      // parseHeader returned null with `buffered` bytes, so the header is longer than that.
      offset += parsed - buffered;
      this.#header = Buffer.alloc(0);
      if (this.#remaining === 0) this.#complete();
    }
    return true;
  }

  #fail(): boolean {
    this.#failed = true;
    return false;
  }

  /** null: need more bytes; false: limit exceeded; number: header length. */
  #parseHeader(): number | null | false {
    const h = this.#header;
    if (h.length < 2) return null;
    const masked = (h[1]! & 0x80) !== 0;
    let length = h[1]! & 0x7f;
    let size = 2;
    if (length === 126) {
      if (h.length < 4) return null;
      length = h.readUInt16BE(2);
      size = 4;
    } else if (length === 127) {
      if (h.length < 10) return null;
      const big = h.readBigUInt64BE(2);
      if (big > BigInt(MAX_FRAME_SIZE)) return false;
      length = Number(big);
      size = 10;
    }
    if (masked) {
      if (h.length < size + 4) return null;
      this.#mask = Buffer.from(h.subarray(size, size + 4));
      size += 4;
    } else this.#mask = null;
    const frame: FrameHeader = { fin: (h[0]! & 0x80) !== 0, opcode: h[0]! & 0x0f, length };
    if (length > MAX_FRAME_SIZE) return false;
    if (frame.opcode < 0x8) {
      this.#message = frame.opcode === 0 ? this.#message + length : length;
      if (this.#message > this.#maxMessage) return false;
    }
    this.#current = frame;
    this.#remaining = length;
    return size;
  }

  #complete(): void {
    const frame = this.#current!;
    this.#current = null;
    let payload: Buffer | null = null;
    if (this.#collectControl && frame.opcode >= 0x8) {
      payload = Buffer.concat(this.#control);
      if (this.#mask) for (let i = 0; i < payload.length; i++) payload[i]! ^= this.#mask[i % 4]!;
      this.#control = [];
    }
    if (frame.opcode < 0x8 && frame.fin) this.#message = 0;
    this.#onFrame(frame, payload);
  }
}

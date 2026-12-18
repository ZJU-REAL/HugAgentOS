// Minimal RFC 6455 for the shell's loopback endpoints: handshake, server frames, one frame-header
// parser, a streaming meter that enforces size limits on relayed bytes without buffering payloads,
// and a reader that assembles a client's masked messages.
import { createHash } from 'node:crypto';
import type { Duplex } from 'node:stream';

const GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';

export const OP_CONTINUATION = 0x0;
export const OP_TEXT = 0x1;
export const OP_BINARY = 0x2;
export const OP_CLOSE = 0x8;
export const OP_PING = 0x9;
export const OP_PONG = 0xa;

export const MAX_FRAME_SIZE = 16 * 1024 * 1024;
/** 2 bytes, 8 of extended length, 4 of mask key. */
const MAX_HEADER_SIZE = 14;
const EMPTY = Buffer.alloc(0);

export function acceptKey(key: string): string {
  return createHash('sha1').update(key + GUID).digest('base64');
}

/** Refuse an upgrade with a plain HTTP response. */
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
export function encodeFrame(opcode: number, payload: Buffer = EMPTY): Buffer {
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
  /** The reserved bits; non-zero only with a negotiated extension (never here). */
  rsv: number;
  opcode: number;
  masked: boolean;
  /** Payload length. */
  length: number;
  /** Header bytes, mask key included; the mask key is the last 4 of them. */
  size: number;
}

/**
 * The frame header at the start of `b`: the header, the number of bytes needed to read it, or
 * null when the payload is longer than `maxLength`.
 */
export function parseFrameHeader(b: Buffer, maxLength: number): FrameHeader | number | null {
  if (b.length < 2) return 2;
  const masked = (b[1]! & 0x80) !== 0;
  let length = b[1]! & 0x7f;
  let size = 2;
  if (length === 126) {
    if (b.length < 4) return 4;
    length = b.readUInt16BE(2);
    size = 4;
  } else if (length === 127) {
    if (b.length < 10) return 10;
    const big = b.readBigUInt64BE(2);
    if (big > BigInt(maxLength)) return null;
    length = Number(big);
    size = 10;
  }
  if (length > maxLength) return null;
  if (masked) size += 4;
  if (b.length < size) return size;
  return { fin: (b[0]! & 0x80) !== 0, rsv: b[0]! & 0x70, opcode: b[0]! & 0x0f, masked, length, size };
}

/**
 * Observes a WebSocket byte stream frame by frame. `push` returns false once a frame exceeds
 * MAX_FRAME_SIZE or a (possibly fragmented) data message exceeds `maxMessage`.
 */
export class FrameMeter {
  #maxMessage: number;
  #onFrame: (frame: FrameHeader) => void;
  /** An unfinished header (fewer than MAX_HEADER_SIZE bytes) carried across chunks. */
  #header = EMPTY;
  #remaining = 0;
  #current: FrameHeader | null = null;
  #message = 0;
  #failed = false;

  constructor(maxMessage: number, onFrame: (frame: FrameHeader) => void = () => {}) {
    this.#maxMessage = maxMessage;
    this.#onFrame = onFrame;
  }

  push(chunk: Buffer): boolean {
    if (this.#failed) return false;
    let offset = 0;
    while (offset < chunk.length) {
      if (this.#current) {
        const take = Math.min(this.#remaining, chunk.length - offset);
        offset += take;
        this.#remaining -= take;
        if (this.#remaining === 0) this.#complete();
        continue;
      }
      // Headers are read in place; only one split across chunks is copied.
      const buffered = this.#header.length;
      const view = buffered === 0
        ? chunk.subarray(offset)
        : Buffer.concat([this.#header, chunk.subarray(offset, offset + MAX_HEADER_SIZE - buffered)]);
      const parsed = parseFrameHeader(view, MAX_FRAME_SIZE);
      if (parsed === null) return this.#fail();
      if (typeof parsed === 'number') {
        this.#header = Buffer.from(view);
        return true;
      }
      offset += parsed.size - buffered;
      this.#header = EMPTY;
      if (!this.#start(parsed)) return this.#fail();
    }
    return true;
  }

  #fail(): boolean {
    this.#failed = true;
    return false;
  }

  /** Counts a data frame towards its message; false when the message is over the limit. */
  #start(frame: FrameHeader): boolean {
    if (frame.opcode < 0x8) {
      this.#message = frame.opcode === OP_CONTINUATION ? this.#message + frame.length : frame.length;
      if (this.#message > this.#maxMessage) return false;
    }
    this.#current = frame;
    this.#remaining = frame.length;
    if (this.#remaining === 0) this.#complete();
    return true;
  }

  #complete(): void {
    const frame = this.#current!;
    this.#current = null;
    if (frame.opcode < 0x8 && frame.fin) this.#message = 0;
    this.#onFrame(frame);
  }
}

export interface Message {
  opcode: number;
  payload: Buffer;
}

/** Client frames are masked; returns complete messages, or null when the stream is invalid. */
export class FrameReader {
  #chunks: Buffer[] = [];
  #buffered = 0;
  /** Bytes the next step needs, so a large frame is joined once and not once per chunk. */
  #need = 2;
  #parts: Buffer[] = [];
  #size = 0;
  #opcode = 0;
  #taken = 0;
  readonly #max: number;

  constructor(max: number) {
    this.#max = max;
  }

  push(chunk: Buffer): Message[] | null {
    this.#chunks.push(chunk);
    this.#buffered += chunk.length;
    const out: Message[] = [];
    if (this.#buffered < this.#need) return out;
    let b = this.#chunks.length === 1 ? chunk : Buffer.concat(this.#chunks);
    for (;;) {
      const need = this.#frame(b, out);
      if (need === null) return null;
      if (need > 0) {
        this.#need = need;
        break;
      }
      b = b.subarray(this.#taken);
    }
    this.#chunks = b.length ? [b] : [];
    this.#buffered = b.length;
    return out;
  }

  /** Reads one frame: 0 when it did (#taken bytes), the bytes it needs, or null when it is invalid. */
  #frame(b: Buffer, out: Message[]): number | null {
    const header = parseFrameHeader(b, this.#max);
    if (header === null) return null;
    if (typeof header === 'number') return header;
    // Client frames are masked, and no extension that uses the reserved bits was negotiated.
    if (!header.masked || header.rsv !== 0) return null;
    const { fin, opcode, length, size } = header;
    const end = size + length;
    if (b.length < end) return end;
    const payload = unmask(b.subarray(size, end), b.subarray(size - 4, size));
    this.#taken = end;
    if (opcode >= 0x8) {
      if (!fin || length > 125) return null;
      out.push({ opcode, payload });
      return 0;
    }
    // A continuation needs a message to continue; a new message needs the last one finished.
    if ((opcode === OP_CONTINUATION) !== (this.#opcode !== 0)) return null;
    if (opcode !== OP_CONTINUATION) this.#opcode = opcode;
    this.#size += payload.length;
    if (this.#size > this.#max) return null;
    this.#parts.push(payload);
    if (fin) {
      out.push({ opcode: this.#opcode, payload: Buffer.concat(this.#parts) });
      this.#parts = [];
      this.#size = 0;
      this.#opcode = 0;
    }
    return 0;
  }
}

function unmask(data: Buffer, mask: Buffer): Buffer {
  const out = Buffer.allocUnsafe(data.length);
  const m0 = mask[0]!, m1 = mask[1]!, m2 = mask[2]!, m3 = mask[3]!;
  let i = 0;
  for (; i + 4 <= data.length; i += 4) {
    out[i] = data[i]! ^ m0;
    out[i + 1] = data[i + 1]! ^ m1;
    out[i + 2] = data[i + 2]! ^ m2;
    out[i + 3] = data[i + 3]! ^ m3;
  }
  for (; i < data.length; i++) out[i] = data[i]! ^ mask[i % 4]!;
  return out;
}

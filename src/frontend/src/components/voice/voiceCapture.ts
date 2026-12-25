import { MAX_VOICE_SECONDS } from '../../constants/chat';

export class VoiceCapture {
  stream: MediaStream | null = null;
  private context: AudioContext | null = null;
  private node: AudioWorkletNode | null = null;
  private chunks: Float32Array[] = [];
  private samples = 0;
  private cancelled = false;
  private timer: ReturnType<typeof setTimeout> | undefined;

  async start(onLimit: () => void, onEnded: () => void): Promise<MediaStream> {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true }, video: false });
    if (this.cancelled) { stream.getTracks().forEach(track => track.stop()); throw new DOMException('Cancelled', 'AbortError'); }
    this.stream = stream;
    stream.getAudioTracks().forEach(track => { track.onended = onEnded; });
    const context = new AudioContext();
    this.context = context;
    await context.resume();
    // Served as its own file: an AudioWorklet module is loaded by URL, not bundled.
    await context.audioWorklet.addModule(new URL('./capture.worklet.js', import.meta.url).href);
    if (this.cancelled) throw new DOMException('Cancelled', 'AbortError');
    const source = context.createMediaStreamSource(stream);
    const node = new AudioWorkletNode(context, 'hugagent-voice-capture', { numberOfInputs: 1, numberOfOutputs: 0, channelCount: 1, channelCountMode: 'explicit' });
    this.node = node;
    node.port.onmessage = (event: MessageEvent<Float32Array>) => {
      if (this.cancelled) return;
      if (this.samples >= context.sampleRate * MAX_VOICE_SECONDS) return;
      this.chunks.push(event.data);
      this.samples += event.data.length;
    };
    source.connect(node);
    this.timer = setTimeout(onLimit, MAX_VOICE_SECONDS * 1000);
    return stream;
  }

  stop(): Blob {
    const rate = this.context?.sampleRate || 48000;
    const chunks = this.chunks;
    this.close();
    return encodeVoiceWav(chunks, rate);
  }

  close() {
    this.cancelled = true;
    clearTimeout(this.timer);
    this.node?.disconnect();
    if (this.node) this.node.port.onmessage = null;
    this.node = null;
    this.stream?.getTracks().forEach(track => { track.onended = null; track.stop(); });
    this.stream = null;
    void this.context?.close().catch(() => {});
    this.context = null;
    this.chunks = [];
  }
}

function encodeVoiceWav(chunks: Float32Array[], rate: number): Blob {
  const length = chunks.reduce((total, chunk) => total + chunk.length, 0);
  const input = new Float32Array(length);
  let offset = 0;
  for (const chunk of chunks) { input.set(chunk, offset); offset += chunk.length; }
  const count = Math.min(16000 * MAX_VOICE_SECONDS, Math.floor(length * 16000 / rate));
  const buffer = new ArrayBuffer(44 + count * 2);
  const view = new DataView(buffer);
  const word = (at: number, text: string) => { for (let i = 0; i < text.length; i++) view.setUint8(at + i, text.charCodeAt(i)); };
  word(0, 'RIFF'); view.setUint32(4, buffer.byteLength - 8, true); word(8, 'WAVE');
  word(12, 'fmt '); view.setUint32(16, 16, true); view.setUint16(20, 1, true);
  view.setUint16(22, 1, true); view.setUint32(24, 16000, true); view.setUint32(28, 32000, true);
  view.setUint16(32, 2, true); view.setUint16(34, 16, true); word(36, 'data'); view.setUint32(40, count * 2, true);
  for (let i = 0; i < count; i++) {
    const start = Math.floor(i * rate / 16000);
    const end = Math.max(start + 1, Math.floor((i + 1) * rate / 16000));
    let total = 0;
    for (let j = start; j < end; j++) total += input[j] || 0;
    const sample = Math.max(-1, Math.min(1, total / (end - start)));
    view.setInt16(44 + i * 2, Math.round(sample * (sample < 0 ? 32768 : 32767)), true);
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

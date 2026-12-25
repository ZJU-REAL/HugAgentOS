// A fake page backend in place of Electron.
import type { BackendContext, BackendPage, BrowserBackend, CdpParams, ContextEvents, ContextOptions } from '../../../src/main/browser-host/index.ts';

export class FakePage implements BackendPage {
  static next = 0;
  readonly targetId = `FRAME${++FakePage.next}`;
  readonly windowId = FakePage.next;
  readonly sent: Array<[string, CdpParams, string | undefined]> = [];
  closed = false;
  release?: (value: unknown) => void;
  size = { width: 1280, height: 800 };
  readonly ctx: FakeContext;
  readonly openerId?: string;
  constructor(ctx: FakeContext, openerId?: string) {
    this.ctx = ctx;
    this.openerId = openerId;
  }
  url() { return 'about:blank'; }
  title() { return ''; }
  async send(method: string, params: CdpParams, child?: string) {
    this.sent.push([method, params, child]);
    if (method === 'Input.dispatchMouseEvent') await new Promise((resolve) => { this.release = resolve; });
    if (method === 'Page.handleJavaScriptDialog') this.release?.(null);
    // The page's debugger announces a new session before it answers.
    if (method === 'Target.attachToTarget') {
      const sessionId = `SESSION${++FakePage.next}`;
      this.ctx.events.event(this, 'Target.attachedToTarget', { sessionId, targetInfo: { targetId: this.targetId, type: 'page' } });
      return { sessionId };
    }
    if (method === 'Target.detachFromTarget') this.ctx.events.event(this, 'Target.detachedFromTarget', { sessionId: params.sessionId });
    return { echoed: method };
  }
  bounds() { return { x: 0, y: 0, ...this.size }; }
  setSize(width: number, height: number) { this.size = { width, height }; }
  close() {
    if (this.closed) return;
    this.closed = true;
    this.ctx.events.closed(this);
  }
}

export class FakeContext implements BackendContext {
  pages: FakePage[] = [];
  disposed = false;
  readonly options: ContextOptions;
  readonly events: ContextEvents;
  constructor(options: ContextOptions, events: ContextEvents) {
    this.options = options;
    this.events = events;
  }
  async createPage() {
    const page = new FakePage(this);
    this.pages.push(page);
    return page;
  }
  setDownloadPath() {}
  cancelDownload() {}
  async getCookies() { return [{ name: 'a', value: 'b', domain: 'x.test', path: '/' }]; }
  async setCookies() {}
  async clearCookies() {}
  async dispose() {
    this.disposed = true;
    for (const page of this.pages) page.close();
  }
}

export function fakeBackend() {
  const contexts: FakeContext[] = [];
  const backend: BrowserBackend = {
    product: 'Chrome/150.0.0.0', userAgent: 'Mozilla/5.0 Chrome/150', jsVersion: '15',
    async createContext(options, events) {
      const context = new FakeContext(options, events);
      contexts.push(context);
      return context;
    },
  };
  return { backend, contexts };
}

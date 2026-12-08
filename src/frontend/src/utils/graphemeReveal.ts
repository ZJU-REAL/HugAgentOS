import { morphChildren, type TextPatch } from './domPatch';

const TEXT_CONTAINER = 'data-jx-reveal-text';
const SKIP_TEXT = 'pre,code,button,svg,math,.katex,[data-jxcit],[data-chart]';
const segmenter = new Intl.Segmenter(undefined, { granularity: 'grapheme' });
/** Beyond this many new graphemes in one patch the text is shown at once. */
const MAX_REVEAL_GRAPHEMES = 2000;

function sharedPrefix(a: string, b: string): number {
  let i = 0;
  while (i < a.length && i < b.length && a[i] === b[i]) i += 1;
  return i;
}

/**
 * Ranges of a non-collapsed selection, or null. Reading the selection right
 * after a DOM mutation forces a synchronous style + layout of the whole
 * document, so callers read it once, before they mutate anything, and test
 * nodes against the returned ranges (intersectsNode needs no layout).
 *
 * The answer is kept until the current task ends: a commit that patches many
 * bodies (opening a chat, a grammar arriving) would otherwise force one full
 * layout per body, because each read follows the previous body's mutations.
 * The user cannot change the selection mid-task, and the returned ranges are
 * live, so they still track the nodes they cover.
 */
let selectionRead: { doc: Document; ranges: Range[] | null } | null = null;

function selectedRanges(doc: Document): Range[] | null {
  if (selectionRead?.doc === doc) return selectionRead.ranges;
  const selection = doc.getSelection();
  let ranges: Range[] | null = null;
  if (selection && !selection.isCollapsed && selection.rangeCount > 0) {
    ranges = [];
    for (let i = 0; i < selection.rangeCount; i += 1) ranges.push(selection.getRangeAt(i));
  }
  selectionRead = { doc, ranges };
  queueMicrotask(() => { selectionRead = null; });
  return ranges;
}

function intersects(ranges: Range[] | null, node: Node): boolean {
  return !!ranges && ranges.some(range => range.intersectsNode(node));
}

const DEFAULT_STAGGER = 65;
const DEFAULT_BACKLOG = 600;
const timingCache = new WeakMap<Document, { stagger: number; backlog: number }>();

/** Reveal pacing comes from CSS custom properties; read them once per document. */
function revealTiming(container: HTMLElement): { stagger: number; backlog: number } {
  const doc = container.ownerDocument;
  const cached = timingCache.get(doc);
  if (cached) return cached;
  const style = getComputedStyle(container);
  const stagger = parseFloat(style.getPropertyValue('--jx-reveal-stagger'));
  const backlog = parseFloat(style.getPropertyValue('--jx-reveal-backlog'));
  // Stylesheet not applied yet: use the defaults without caching them.
  if (!Number.isFinite(stagger) || !Number.isFinite(backlog)) {
    return { stagger: DEFAULT_STAGGER, backlog: DEFAULT_BACKLOG };
  }
  const timing = { stagger, backlog };
  timingCache.set(doc, timing);
  return timing;
}

function isRevealText(node: Text): boolean {
  return !!node.textContent?.trim() && !node.parentElement?.closest(SKIP_TEXT);
}

/** Cut only a changed suffix; the stable text nodes retain browser selections. */
function trimSuffix(el: HTMLElement, length: number) {
  const walker = el.ownerDocument.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  let node = walker.nextNode();
  let remaining = length;
  while (node) {
    const size = node.textContent?.length ?? 0;
    if (remaining <= size) {
      const range = el.ownerDocument.createRange();
      range.setStart(node, remaining);
      range.setEnd(el, el.childNodes.length);
      range.deleteContents();
      return;
    }
    remaining -= size;
    node = walker.nextNode();
  }
}

/** One display controller per message body. It never owns protocol or persisted state. */
export class GraphemeReveal {
  private previousText = '';
  private snapshot: number | undefined;
  private nextStart = 0;
  private pending = new Set<HTMLElement>();
  private finished = new Set<HTMLElement>();
  private flushScheduled = false;

  private finish(span: HTMLElement, ranges: Range[] | null) {
    this.pending.delete(span);
    span.removeAttribute('class');
    span.removeAttribute('style');
    const parent = span.parentElement;
    // Removing a selected node invalidates the browser's range, even if its
    // replacement has identical text. Keep that node until a later render.
    if (!parent || intersects(ranges, span)) return;
    span.replaceWith(span.ownerDocument.createTextNode(span.textContent ?? ''));
    if (parent.childElementCount === 0 && !intersects(ranges, parent)) parent.normalize();
  }

  /** animationend fires once per grapheme; finish them in one batch per frame. */
  private queueFinish(span: HTMLElement) {
    this.finished.add(span);
    if (this.flushScheduled) return;
    this.flushScheduled = true;
    const view = span.ownerDocument.defaultView;
    const flush = () => {
      this.flushScheduled = false;
      const spans = [...this.finished].filter(item => this.pending.has(item));
      this.finished.clear();
      if (spans.length === 0) return;
      const ranges = selectedRanges(spans[0].ownerDocument);
      for (const item of spans) this.finish(item, ranges);
    };
    if (view?.requestAnimationFrame) view.requestAnimationFrame(flush);
    else setTimeout(flush, 0);
  }

  settle(ranges?: Range[] | null) {
    this.finished.clear();
    if (this.pending.size > 0) {
      const first = this.pending.values().next().value as HTMLElement;
      const current = ranges === undefined ? selectedRanges(first.ownerDocument) : ranges;
      for (const span of [...this.pending]) this.finish(span, current);
    }
    this.nextStart = 0;
  }

  /**
   * Take over a body whose DOM already holds `html` (first mount of a settled
   * message): nothing to patch, only remember its text for a later stream.
   */
  adopt(container: HTMLElement, snapshot?: number) {
    let text = '';
    const walker = container.ownerDocument.createTreeWalker(container, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (isRevealText(node as Text)) text += node.textContent;
    }
    this.previousText = text;
    this.snapshot = snapshot;
    this.nextStart = 0;
  }

  patch(container: HTMLElement, html: string, streaming: boolean, snapshot?: number) {
    const template = container.ownerDocument.createElement('template');
    template.innerHTML = html;
    const starts = new WeakMap<Node, number>();
    let nextText = '';
    const walker = container.ownerDocument.createTreeWalker(template.content, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!isRevealText(node as Text)) continue;
      starts.set(node, nextText.length);
      nextText += node.textContent;
    }
    const reduced = container.ownerDocument.defaultView?.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const restored = snapshot !== undefined && snapshot !== this.snapshot;
    let revealing = streaming && !reduced && !restored;
    let prefix = revealing ? sharedPrefix(this.previousText, nextText) : nextText.length;
    let count = revealing ? [...segmenter.segment(nextText.slice(prefix))].length : 0;
    // A body mounted mid-stream (e.g. a panel opened on a long run) would wrap
    // everything received so far in animated spans and lock the main thread.
    if (count > MAX_REVEAL_GRAPHEMES) {
      revealing = false;
      prefix = nextText.length;
      count = 0;
    }
    // One selection read per patch, before any mutation (see selectedRanges).
    const ranges = selectedRanges(container.ownerDocument);
    if (!revealing) this.settle(ranges);
    for (const span of this.pending) if (!span.isConnected) this.pending.delete(span);

    const { stagger, backlog } = revealing ? revealTiming(container) : { stagger: 0, backlog: 0 };
    const now = performance.now();
    let cursor = Math.min(now + backlog, Math.max(now, this.nextStart));
    // Keep normal 30ms pacing, but catch up for large server bursts. The
    // animation backlog is bounded independently of model/network speed.
    const interval = Math.min(stagger, Math.max(0, (backlog - (cursor - now)) / Math.max(1, count - 1)));

    const textPatch: TextPatch = (oldNode, newNode) => {
      const start = starts.get(newNode);
      if (start === undefined) return undefined;
      const text = newNode.data;
      const el = oldNode instanceof HTMLElement && oldNode.hasAttribute(TEXT_CONTAINER)
        ? oldNode : container.ownerDocument.createElement('span');
      el.setAttribute(TEXT_CONTAINER, '');
      const previous = el.textContent ?? '';
      if (previous === text) return el;
      if (!revealing || start + text.length <= prefix) {
        if (text.startsWith(previous)) el.append(container.ownerDocument.createTextNode(text.slice(previous.length)));
        else el.textContent = text;
        if (!intersects(ranges, el)) el.normalize();
        return el;
      }
      const segments = [...segmenter.segment(text)];
      const common = sharedPrefix(previous, text);
      // A network chunk can end inside a combining sequence or ZWJ emoji.
      // Rebuild that final grapheme rather than exposing a detached suffix.
      let stable = 0;
      for (const part of segments) {
        const end = part.index + part.segment.length;
        if (end > common) break;
        stable = end;
      }
      trimSuffix(el, stable);
      const fragment = container.ownerDocument.createDocumentFragment();
      for (const part of segments) {
        if (part.index < stable) continue;
        if (!revealing || start + part.index < prefix) {
          fragment.append(container.ownerDocument.createTextNode(part.segment));
          continue;
        }
        const span = container.ownerDocument.createElement('span');
        span.className = 'jx-grapheme';
        span.textContent = part.segment;
        span.style.setProperty('--jx-reveal-delay', `${Math.max(0, cursor - now)}ms`);
        cursor += interval;
        this.pending.add(span);
        span.addEventListener('animationend', () => this.queueFinish(span), { once: true });
        fragment.append(span);
      }
      el.append(fragment);
      return el;
    };
    morphChildren(container, template.content, textPatch);
    this.nextStart = cursor;
    this.previousText = nextText;
    this.snapshot = snapshot;
  }
}
